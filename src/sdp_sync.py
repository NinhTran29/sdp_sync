import argparse
import json
import pandas as pd
import time
import os
import shutil
import subprocess
import schedule
from datetime import datetime
from config import (
    OUTPUT,
    LOG_FILE,
    TIME_FILE,
    LOCK_FILE,
)
from utils.api_helper import (
    get_all_ids,
    get_created_ids,
    get_ticket_detail,
    get_ticket_history,
    get_updated_ids,
)
from utils.csv_helper import parse_sdp_date, save_to_csv
from utils.powerbi_refresh import refresh_powerbi

OLD_COLS = [
    "id", "subject", "short_description", "created_time",
    "status", "priority", "technician", "group", "requester",
    "Phan loai", "Phan loai chi tiet", "Ly do Onhold",
    "Issue trung lap", "Trang thai theo 5249",
    "Don vi KH cap 1", "Don vi KH cap 2", "Short Description",
]
HTDV_GROUPS = {
    "L1.SERVICEDESK.BS12",
    "L1.SERVICEDESK.TC",
    "L1.SERVICEDESK",
}
HTDV_UNASSIGNED_SINCE_COLUMN = "HTDV Chưa assign từ"
HTDV_WAIT_THRESHOLD_MINUTES = 50
HTDV_TERMINAL_STATUSES = {"closed", "resolved", "cancelled", "canceled", "completed"}
SYNC_OVERLAP_MS = 2 * 60 * 1000
NEW_TICKET_LOOKBACK_MS = 7 * 24 * 60 * 60 * 1000
TRANSFER_COLUMNS = [
    "Người chuyển từ HTDV",
    "Email người chuyển từ HTDV",
    "Thời điểm chuyển từ HTDV",
    "Nhóm HTDV ban đầu",
    "Đơn vị nhận xử lý",
    "Technician được gán khi chuyển",
]
HISTORY_CHECKPOINT_FILE = os.path.join(
    os.path.dirname(OUTPUT), "sdp_classification_backfill.jsonl"
)
RECONCILE_BATCH_SIZE = 20
RECONCILE_CHECKPOINT_FILE = os.path.join(
    os.path.dirname(OUTPUT), "sdp_reconcile_state.json"
)
ID_AUDIT_REPORT_FILE = os.path.join(
    os.path.dirname(OUTPUT), "sdp_id_reconciliation_latest.json"
)

def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def notify_task_started(reconcile=False):
    if os.name != "nt":
        return

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    notification_script = os.path.join(
        project_root, "scripts", "show_sync_notification.ps1"
    )
    task_name = "Reconcile" if reconcile else "Incremental"
    command = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        notification_script,
        "-Title",
        f"SDP Sync - {task_name}",
        "-Message",
        f"Task {task_name} đang chạy. Bấm thông báo để mở nhật ký.",
        "-LogPath",
        LOG_FILE,
    ]

    try:
        with open(LOG_FILE, "a", encoding="utf-8") as notification_log:
            subprocess.Popen(
                command,
                cwd=project_root,
                stdin=subprocess.DEVNULL,
                stdout=notification_log,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except OSError as exc:
        log(f"Khong the khoi tao thong bao Windows: {exc}")


def safe_get(obj, *keys):
    for key in keys:
        if obj is None or not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _is_blank(value):
    return value is None or str(value).strip().casefold() in {"", "none", "nan", "null"}


def _is_current_hdtv_unassigned(record):
    group = str(record.get("Group") or "").strip().upper()
    technician_is_empty = _is_blank(record.get("Technician"))
    status = str(record.get("Request Status") or "").strip().casefold()
    return (
        group in HTDV_GROUPS
        and technician_is_empty
        and status not in HTDV_TERMINAL_STATUSES
    )


def find_hdtv_unassigned_since(histories, created_time, group, technician):
    if (
        str(group or "").strip().upper() not in HTDV_GROUPS
        or not _is_blank(technician)
    ):
        return None

    events = []
    for history in histories:
        try:
            timestamp = int((history.get("time") or {}).get("value", 0))
        except (TypeError, ValueError):
            continue
        changes = [
            change
            for change in history.get("diff") or []
            if str(change.get("field", "")).strip().casefold() in {"group", "technician"}
        ]
        if changes:
            events.append((timestamp, changes))
    events.sort(key=lambda event: event[0])

    first_group_change = next(
        (
            change
            for _, changes in events
            for change in changes
            if str(change.get("field", "")).strip().casefold() == "group"
        ),
        None,
    )
    first_technician_change = next(
        (
            change
            for _, changes in events
            for change in changes
            if str(change.get("field", "")).strip().casefold() == "technician"
        ),
        None,
    )
    group_state = (
        first_group_change.get("previous_value") if first_group_change else group
    )
    technician_state = (
        first_technician_change.get("previous_value")
        if first_technician_change else technician
    )
    created_at = pd.to_datetime(created_time, errors="coerce")
    is_unassigned = (
        str(group_state or "").strip().upper() in HTDV_GROUPS
        and _is_blank(technician_state)
    )
    unassigned_since = created_at if is_unassigned and not pd.isna(created_at) else None

    for timestamp_ms, changes in events:
        was_unassigned = (
            str(group_state or "").strip().upper() in HTDV_GROUPS
            and _is_blank(technician_state)
        )
        for change in changes:
            field = str(change.get("field", "")).strip().casefold()
            if field == "group":
                group_state = change.get("current_value")
            elif field == "technician":
                technician_state = change.get("current_value")
        is_unassigned = (
            str(group_state or "").strip().upper() in HTDV_GROUPS
            and _is_blank(technician_state)
        )
        if is_unassigned and not was_unassigned:
            unassigned_since = datetime.fromtimestamp(timestamp_ms / 1000)
        elif was_unassigned and not is_unassigned:
            unassigned_since = None

    if unassigned_since is None:
        return None
    return pd.Timestamp(unassigned_since).strftime("%Y-%m-%d %H:%M:%S")


def populate_missing_hdtv_unassigned_since(df, log):
    result = df.copy()
    if HTDV_UNASSIGNED_SINCE_COLUMN not in result.columns:
        result[HTDV_UNASSIGNED_SINCE_COLUMN] = ""

    for index, row in result.iterrows():
        if (
            not _is_current_hdtv_unassigned(row)
            or not _is_blank(row.get(HTDV_UNASSIGNED_SINCE_COLUMN))
        ):
            continue
        ticket_id = str(row.get("Request ID", "")).strip()
        try:
            history = get_ticket_history(ticket_id, log)
            timestamp = find_hdtv_unassigned_since(
                history,
                row.get("Created Time"),
                row.get("Group"),
                row.get("Technician"),
            )
            if timestamp:
                result.at[index, HTDV_UNASSIGNED_SINCE_COLUMN] = timestamp
        except Exception as exc:
            log(f"    Khong xac dinh duoc thoi diem chua assign ticket {ticket_id}: {exc}")
    return result


def apply_hdtv_wait_metrics(df, now=None):
    result = df.copy()
    if HTDV_UNASSIGNED_SINCE_COLUMN not in result.columns:
        result[HTDV_UNASSIGNED_SINCE_COLUMN] = ""

    is_unassigned = result.apply(_is_current_hdtv_unassigned, axis=1)
    since = pd.to_datetime(result[HTDV_UNASSIGNED_SINCE_COLUMN], errors="coerce")
    current_time = pd.Timestamp.now() if now is None else pd.Timestamp(now)
    age_minutes = ((current_time - since).dt.total_seconds() / 60).clip(lower=0)
    has_age = is_unassigned & since.notna()

    result["HTDV Chưa assign"] = is_unassigned.map({True: "TRUE", False: "FALSE"})
    minutes = pd.Series("", index=result.index, dtype=object)
    minutes.loc[has_age] = age_minutes.loc[has_age].astype(int).astype(str)
    result["HTDV Phút chưa assign"] = minutes

    bucket = pd.Series("", index=result.index, dtype=object)
    over_threshold = has_age & age_minutes.ge(HTDV_WAIT_THRESHOLD_MINUTES)
    bucket.loc[over_threshold] = "≥50 phút"
    result["HTDV Khung chưa assign"] = bucket
    return result


def find_first_hdtv_transfer(
    histories,
    current_group=None,
    current_technician=None,
    current_creator=None,
    current_creator_email=None,
    created_time=None,
):
    transfers = []
    for history in histories:
        changes = history.get("diff") or []
        group_change = next(
            (
                change
                for change in changes
                if str(change.get("field", "")).strip().casefold() == "group"
            ),
            None,
        )
        if group_change is None:
            continue

        previous_group = str(group_change.get("previous_value") or "").strip()
        current_group = str(group_change.get("current_value") or "").strip()
        if (
            previous_group.upper() not in HTDV_GROUPS
            or not current_group
            or current_group.upper() in HTDV_GROUPS
        ):
            continue

        time_info = history.get("time") or {}
        try:
            timestamp = int(time_info.get("value", 0))
        except (TypeError, ValueError):
            timestamp = 0
        actor = history.get("by") or {}
        technician = next(
            (
                change.get("current_value")
                for change in changes
                if str(change.get("field", "")).strip().casefold() == "technician"
            ),
            None,
        )
        transfers.append((timestamp, {
            "Người chuyển từ HTDV": actor.get("name"),
            "Email người chuyển từ HTDV": actor.get("email_id"),
            "Thời điểm chuyển từ HTDV": time_info.get("display_value"),
            "Nhóm HTDV ban đầu": previous_group,
            "Đơn vị nhận xử lý": current_group,
            "Technician được gán khi chuyển": technician,
        }))

    if not transfers:
        on_hold_handlers = []
        for history in histories:
            status_change = next(
                (
                    change
                    for change in history.get("diff") or []
                    if (
                        str(change.get("field", "")).strip().casefold() == "status"
                        and str(change.get("current_value", ""))
                        .strip()
                        .casefold()
                        .replace(" ", "") in {"onhold", "on_hold"}
                    )
                ),
                None,
            )
            if status_change is None:
                continue
            actor = history.get("by") or {}
            if not actor.get("name"):
                continue
            try:
                timestamp = int((history.get("time") or {}).get("value", 0))
            except (TypeError, ValueError):
                timestamp = 0
            on_hold_handlers.append((timestamp, actor, history.get("time") or {}))

        if on_hold_handlers:
            _, actor, time_info = min(on_hold_handlers, key=lambda item: item[0])
            group = (
                current_group
                if str(current_group or "").strip().upper() in HTDV_GROUPS
                else None
            )
            return {
                "Người chuyển từ HTDV": actor.get("name"),
                "Email người chuyển từ HTDV": actor.get("email_id"),
                "Thời điểm chuyển từ HTDV": time_info.get("display_value"),
                "Nhóm HTDV ban đầu": group,
                "Đơn vị nhận xử lý": group,
                "Technician được gán khi chuyển": current_technician or actor.get("name"),
            }

        technician_name = str(current_technician or "").strip()
        if (
            technician_name
            and str(current_group or "").strip().upper() in HTDV_GROUPS
        ):
            technician_key = technician_name.casefold()
            assignment_events = []
            technician_email = None
            for history in histories:
                time_info = history.get("time") or {}
                try:
                    timestamp = int(time_info.get("value", 0))
                except (TypeError, ValueError):
                    timestamp = 0
                actor = history.get("by") or {}
                if str(actor.get("name") or "").strip().casefold() == technician_key:
                    technician_email = actor.get("email_id") or technician_email

                for change in history.get("diff") or []:
                    if (
                        str(change.get("field", "")).strip().casefold() == "technician"
                        and str(change.get("current_value") or "").strip().casefold()
                        == technician_key
                    ):
                        assignment_events.append((timestamp, time_info))

                if (
                    str(history.get("operation_name", "")).strip().casefold() == "created"
                    and str(actor.get("name") or "").strip().casefold() == technician_key
                ):
                    assignment_events.append((timestamp, time_info))

            if assignment_events:
                _, time_info = min(assignment_events, key=lambda item: item[0])
                return {
                    "Người chuyển từ HTDV": technician_name,
                    "Email người chuyển từ HTDV": technician_email or current_creator_email,
                    "Thời điểm chuyển từ HTDV": time_info.get("display_value"),
                    "Nhóm HTDV ban đầu": current_group,
                    "Đơn vị nhận xử lý": current_group,
                    "Technician được gán khi chuyển": technician_name,
                }

            creator_key = str(current_creator or "").strip().casefold()
            if creator_key and creator_key == technician_key:
                created_at = pd.to_datetime(created_time, errors="coerce")
                if not pd.isna(created_at):
                    return {
                        "Người chuyển từ HTDV": technician_name,
                        "Email người chuyển từ HTDV": technician_email or current_creator_email,
                        "Thời điểm chuyển từ HTDV": created_at.strftime("%d/%m/%Y %H:%M"),
                        "Nhóm HTDV ban đầu": current_group,
                        "Đơn vị nhận xử lý": current_group,
                        "Technician được gán khi chuyển": technician_name,
                    }
        return dict.fromkeys(TRANSFER_COLUMNS)
    return min(transfers, key=lambda item: item[0])[1]


def calc_sla_resolution_hours(created, dueby):
    if not created or not dueby:
        return None
    try:
        fmt   = "%Y-%m-%d %H:%M:%S"
        delta = datetime.strptime(str(dueby), fmt) - datetime.strptime(str(created), fmt)
        return round(delta.total_seconds() / 3600, 2)
    except:
        return None

def flatten(r):
    created_time   = parse_sdp_date(safe_get(r, "created_time",      "display_value"))
    dueby_time     = parse_sdp_date(safe_get(r, "due_by_time",       "display_value"))
    resolved_time  = parse_sdp_date(safe_get(r, "resolved_time",     "display_value"))
    completed_time = parse_sdp_date(safe_get(r, "completed_time",    "display_value"))
    onhold_time    = parse_sdp_date(safe_get(r, "onhold_time",       "display_value"))
    updated_time   = parse_sdp_date(safe_get(r, "last_updated_time", "display_value"))
    return {
        "Request ID":               r.get("id"),
        "Subject":                  r.get("subject"),
        "Request Mode":             safe_get(r, "mode",             "name"),
        "Service Category":         safe_get(r, "service_category", "name"),
        "Category":                 safe_get(r, "category",         "name"),
        "Subcategory":              safe_get(r, "subcategory",      "name"),
        "Item":                     safe_get(r, "item",             "name"),
        "Requester":                safe_get(r, "requester",        "name"),
        "Technician":               safe_get(r, "technician",       "name"),
        "Group":                    safe_get(r, "group",            "name"),
        "Request Status":           safe_get(r, "status",           "name"),
        "Priority":                 safe_get(r, "priority",         "name"),
        "Site":                     safe_get(r, "site",             "name"),
        "Created By":               safe_get(r, "created_by",       "name"),
        "SLA":                      safe_get(r, "sla",              "name"),
        "Overdue Status":           "TRUE" if r.get("is_overdue") else "FALSE",
        "Created Time":             created_time,
        "DueBy Time":               dueby_time,
        "Resolved Time":            resolved_time,
        "Completed Time":           completed_time,
        "Onhold time":              onhold_time,
        "Time Elapsed":             safe_get(r, "time_elapsed",     "display_value"),
        "Last Updated Time":        updated_time,
        "SLA resolution time":      calc_sla_resolution_hours(created_time, dueby_time),
        "Phân loại":                safe_get(r, "udf_fields", "udf_pick_2712"),
        "Phân loại chi tiết":       safe_get(r, "udf_fields", "udf_pick_2713"),
        "Lý do Onhold":             safe_get(r, "udf_fields", "udf_pick_3908"),
        "Issue trùng lặp":          safe_get(r, "udf_fields", "udf_pick_2714"),
        "Trạng thái theo 5249":     safe_get(r, "udf_fields", "udf_pick_4504"),
        "Đơn vị khách hàng cấp 1": safe_get(r, "udf_fields", "udf_pick_2706"),
        "Đơn vị khách hàng cấp 2": safe_get(r, "udf_fields", "udf_pick_2707"),
        HTDV_UNASSIGNED_SINCE_COLUMN: None,
        **dict.fromkeys(TRANSFER_COLUMNS),
    }

def load_last_sync_time():
    if os.path.exists(TIME_FILE):
        with open(TIME_FILE, "r") as f:
            data = json.load(f)
            return data.get("last_sync_ms", 0)
    return 0

def save_last_sync_time(timestamp_ms=None):
    if timestamp_ms is None:
        timestamp_ms = int(datetime.now().timestamp() * 1000)
    temporary_path = f"{TIME_FILE}.tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as f:
            json.dump({"last_sync_ms": int(timestamp_ms)}, f)
        os.replace(temporary_path, TIME_FILE)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def load_reconcile_checkpoint(active_ids):
    active_ids = list(dict.fromkeys(str(ticket_id) for ticket_id in active_ids))
    state = {}
    if os.path.isfile(RECONCILE_CHECKPOINT_FILE):
        try:
            with open(RECONCILE_CHECKPOINT_FILE, "r", encoding="utf-8") as checkpoint:
                state = json.load(checkpoint)
        except (OSError, json.JSONDecodeError):
            state = {}

    saved_ids = state.get("ticket_ids", [])
    if not isinstance(saved_ids, list):
        saved_ids = []
    saved_ids = [str(ticket_id) for ticket_id in saved_ids]
    try:
        cursor = max(0, min(int(state.get("next_index", 0)), len(saved_ids)))
    except (TypeError, ValueError):
        cursor = 0

    active_set = set(active_ids)
    completed = list(dict.fromkeys(
        ticket_id for ticket_id in saved_ids[:cursor] if ticket_id in active_set
    ))
    remaining = [
        ticket_id for ticket_id in saved_ids[cursor:]
        if ticket_id in active_set and ticket_id not in completed
    ]
    queued = set(completed) | set(remaining)
    additions = [ticket_id for ticket_id in active_ids if ticket_id not in queued]
    ticket_ids = [*completed, *remaining, *additions]
    next_index = len(completed)

    if next_index >= len(ticket_ids):
        ticket_ids = active_ids
        next_index = 0

    batch_ids = ticket_ids[next_index:next_index + RECONCILE_BATCH_SIZE]
    return ticket_ids, next_index, batch_ids


def save_reconcile_checkpoint(ticket_ids, next_index):
    temporary_path = f"{RECONCILE_CHECKPOINT_FILE}.tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as checkpoint:
            json.dump(
                {"ticket_ids": ticket_ids, "next_index": int(next_index)},
                checkpoint,
            )
        os.replace(temporary_path, RECONCILE_CHECKPOINT_FILE)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def save_csv_atomically(df, path):
    temporary_path = f"{path}.tmp"
    try:
        save_to_csv(df, temporary_path)
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def _lock_owner_is_running():
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as f:
            process_id = int(f.read().strip())
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            process_query_limited_information = 0x1000
            still_active = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [
                wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
            ]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
            ]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.OpenProcess(
                process_query_limited_information, False, process_id
            )
            if not handle:
                return ctypes.get_last_error() != 87
            try:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return True
                return exit_code.value == still_active
            finally:
                kernel32.CloseHandle(handle)

        os.kill(process_id, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def _acquire_lock(wait_for_lock=False):
    waiting_logged = False
    while True:
        try:
            with open(LOCK_FILE, "x", encoding="utf-8") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            if _lock_owner_is_running():
                if not wait_for_lock:
                    log("Co tien trinh khac dang chay — bo qua lan nay")
                    return False
                if not waiting_logged:
                    log("Reconciliation dang doi incremental hien tai ket thuc...")
                    waiting_logged = True
                time.sleep(2)
                continue
            log("Phat hien lock cu, dang xoa lock stale...")
            try:
                os.remove(LOCK_FILE)
            except FileNotFoundError:
                continue


def _save_id_audit_report(report):
    temporary_path = f"{ID_AUDIT_REPORT_FILE}.tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
        os.replace(temporary_path, ID_AUDIT_REPORT_FILE)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def reconcile_ids():
    if not _acquire_lock(wait_for_lock=True):
        return False

    started_at = datetime.now()
    report = {
        "status": "failed",
        "started_at": started_at.isoformat(timespec="seconds"),
        "csv_count_before": None,
        "sdp_count": None,
        "missing_in_csv": [],
        "csv_only": [],
        "confirmed_removed": [],
        "removal_reasons": {},
        "retained_unlisted": [],
        "tickets_disappeared_during_audit": [],
        "error": None,
    }

    try:
        if not os.path.isfile(OUTPUT):
            raise RuntimeError("CSV snapshot is missing; cannot reconcile IDs")

        existing_df = pd.read_csv(OUTPUT, dtype=str, keep_default_na=False)
        if "Request ID" not in existing_df.columns:
            raise RuntimeError("CSV is missing the Request ID column")

        existing_ids = existing_df["Request ID"].astype(str).str.strip()
        invalid_mask = ~existing_ids.str.fullmatch(r"\d+")
        if invalid_mask.any():
            raise RuntimeError(
                f"CSV contains {int(invalid_mask.sum())} blank or invalid Request IDs"
            )
        if existing_ids.duplicated().any():
            raise RuntimeError("CSV contains duplicate Request IDs; refusing to reconcile")

        existing_id_set = set(existing_ids)
        previous_records = {
            str(record["Request ID"]).strip(): record
            for record in existing_df.to_dict("records")
        }
        sdp_id_values = get_all_ids(log)
        if any(ticket_id is None or not str(ticket_id).strip().isdigit()
               for ticket_id in sdp_id_values):
            raise RuntimeError("SDP returned a blank or invalid ticket ID")
        sdp_ids = list(dict.fromkeys(str(ticket_id).strip() for ticket_id in sdp_id_values))
        sdp_id_set = set(sdp_ids)
        missing_ids = sorted(sdp_id_set - existing_id_set, key=int)
        csv_only_ids = sorted(existing_id_set - sdp_id_set, key=int)

        report["csv_count_before"] = len(existing_id_set)
        report["sdp_count"] = len(sdp_id_set)
        report["missing_in_csv"] = missing_ids
        report["csv_only"] = csv_only_ids
        log(
            f"ID reconciliation: SDP={len(sdp_id_set)}, CSV={len(existing_id_set)}, "
            f"thieu trong CSV={len(missing_ids)}, chi co trong CSV={len(csv_only_ids)}"
        )

        confirmed_removed = []
        retained_unlisted = []
        for index, ticket_id in enumerate(csv_only_ids, 1):
            detail = get_ticket_detail(ticket_id, log)
            is_trashed = detail is not None and str(
                detail.get("is_trashed", False)
            ).strip().casefold() in {"true", "1"}
            if detail is None or is_trashed:
                confirmed_removed.append(ticket_id)
                report["removal_reasons"][ticket_id] = (
                    "not_found" if detail is None else "trashed"
                )
            else:
                retained_unlisted.append(ticket_id)
            if index % 50 == 0:
                log(f"  Xac minh ID chi co trong CSV: {index}/{len(csv_only_ids)}")
            time.sleep(0.5)

        new_rows = []
        disappeared_ids = []
        for index, ticket_id in enumerate(missing_ids, 1):
            detail = get_ticket_detail(ticket_id, log)
            if detail is None:
                disappeared_ids.append(ticket_id)
                continue

            row = flatten(detail)
            if str(row.get("Request ID", "")).strip() != ticket_id:
                raise RuntimeError(f"SDP detail ID mismatch for ticket {ticket_id}")
            history = get_ticket_history(ticket_id, log)
            row.update(find_first_hdtv_transfer(
                history,
                row.get("Group"),
                row.get("Technician"),
                safe_get(detail, "created_by", "name"),
                safe_get(detail, "created_by", "email_id"),
                row.get("Created Time"),
            ))
            row[HTDV_UNASSIGNED_SINCE_COLUMN] = find_hdtv_unassigned_since(
                history,
                row.get("Created Time"),
                row.get("Group"),
                row.get("Technician"),
            )
            new_rows.append(row)
            if index % 50 == 0:
                log(f"  Bo sung ID thieu: {index}/{len(missing_ids)}")
            time.sleep(0.5)

        report["confirmed_removed"] = confirmed_removed
        report["retained_unlisted"] = retained_unlisted
        report["tickets_disappeared_during_audit"] = disappeared_ids
        if retained_unlisted or disappeared_ids:
            report["status"] = "mismatch_unresolved"
            log(
                f"Khong ghi CSV: {len(retained_unlisted)} ID van truy cap duoc nhung "
                f"khong co trong danh sach SDP, {len(disappeared_ids)} ID bien mat "
                "trong luc audit"
            )
            return False

        keep_mask = ~existing_ids.isin(confirmed_removed)
        combined = pd.concat(
            [existing_df.loc[keep_mask], pd.DataFrame(new_rows)],
            ignore_index=True,
        )
        combined["Request ID"] = pd.to_numeric(combined["Request ID"], errors="coerce")
        if combined["Request ID"].isna().any():
            raise RuntimeError("Reconciled CSV contains an invalid Request ID")
        combined["Request ID"] = combined["Request ID"].astype("Int64")
        combined = combined.drop_duplicates(subset=["Request ID"], keep="last")
        combined = combined.sort_values("Request ID", ascending=False).reset_index(drop=True)

        actual_ids = set(combined["Request ID"].astype(str))
        if actual_ids != sdp_id_set:
            raise RuntimeError(
                "ID sets still differ after reconciliation; CSV was not changed"
            )

        combined = apply_hdtv_wait_metrics(combined)
        changed = bool(missing_ids or confirmed_removed)
        if changed:
            backup_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            month_dir = datetime.now().strftime("%Y_%m")
            archive_dir = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
            os.makedirs(archive_dir, exist_ok=True)
            backup_path = os.path.join(
                archive_dir, f"sdp_data_before_id_reconcile_{backup_stamp}.csv"
            )
            shutil.copy2(OUTPUT, backup_path)
            save_csv_atomically(combined, OUTPUT)
            archive_path = os.path.join(
                archive_dir, f"sdp_data_id_reconcile_{backup_stamp}.csv"
            )
            save_csv_atomically(combined, archive_path)
            report["backup_path"] = backup_path
            log(f"Da luu backup truoc ID reconciliation: {backup_path}")

        report["status"] = "success"
        report["csv_count_after"] = len(actual_ids)
        report["added_count"] = len(new_rows)
        report["removed_count"] = len(confirmed_removed)
        log(
            f"ID reconciliation thanh cong: CSV={len(actual_ids)}, "
            f"them={len(new_rows)}, xoa da xac minh={len(confirmed_removed)}"
        )
        refresh_powerbi(log, data_changed=changed)
        return True
    except Exception as exc:
        report["error"] = str(exc)
        log(f"ID reconciliation that bai; giu nguyen CSV: {exc}")
        return False
    finally:
        report["finished_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            _save_id_audit_report(report)
        except Exception as exc:
            log(f"Khong ghi duoc ID reconciliation report: {exc}")
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)


# -------------------------------------------------------
# HAM CHINH
# -------------------------------------------------------
def fetch_all(full_sync=False, reconcile=False, notify_start=False):
    if not _acquire_lock(wait_for_lock=reconcile):
        return False

    try:
        if full_sync and reconcile:
            raise ValueError("FULL SYNC and ID reconciliation cannot run together")
        log("=" * 50)
        mode = "FULL SYNC" if full_sync else "ACTIVE TICKET RECONCILIATION" if reconcile else "INCREMENTAL SYNC"
        log(f"Bat dau {mode}...")
        if notify_start:
            notify_task_started(reconcile=reconcile)
        sync_started_ms = int(datetime.now().timestamp() * 1000)

        existing_df = pd.DataFrame()
        previous_records = {}
        if os.path.exists(OUTPUT):
            previous_df = pd.read_csv(OUTPUT, dtype=str, keep_default_na=False)
            if "Request ID" not in previous_df.columns and "id" in previous_df.columns:
                previous_df = previous_df.rename(columns={"id": "Request ID"})
            if not full_sync:
                existing_df = previous_df
                log(f"Doc du lieu cu: {len(existing_df)} ban ghi")
            if "Request ID" in previous_df.columns:
                previous_records = {
                    str(record["Request ID"]).strip(): record
                    for record in previous_df.to_dict("records")
                    if not _is_blank(record.get("Request ID"))
                }

        if full_sync:
            ids_to_fetch = get_all_ids(log)
            log(f"Full sync: {len(ids_to_fetch)} IDs tu API")
        elif reconcile:
            existing_records = {
                str(record.get("Request ID", "")).strip(): record
                for record in existing_df.to_dict("records")
                if not _is_blank(record.get("Request ID"))
            }
            active_ids = [
                ticket_id
                for ticket_id, record in existing_records.items()
                if str(record.get("Request Status") or "").strip().casefold()
                not in HTDV_TERMINAL_STATUSES
            ]
            checkpoint_ids, checkpoint_index, ids_to_fetch = (
                load_reconcile_checkpoint(active_ids)
            )
            log(
                f"Active reconciliation: {len(active_ids)} tickets dang mo; "
                f"lo {checkpoint_index + 1}-"
                f"{checkpoint_index + len(ids_to_fetch)}/{len(checkpoint_ids)} "
                f"({len(ids_to_fetch)} ticket) can tai"
            )
        else:
            since_ms = max(0, load_last_sync_time() - SYNC_OVERLAP_MS)
            updated_ids = get_updated_ids(since_ms, log)
            created_since_ms = max(0, sync_started_ms - NEW_TICKET_LOOKBACK_MS)
            created_ids = get_created_ids(created_since_ms, log)
            existing_ids = {
                str(ticket_id).strip()
                for ticket_id in existing_df.get("Request ID", pd.Series(dtype=str))
                if not _is_blank(ticket_id)
            }
            new_ids = [
                str(ticket_id).strip() for ticket_id in created_ids
                if str(ticket_id).strip() not in existing_ids
            ]
            ids_to_fetch = list(dict.fromkeys([*updated_ids, *new_ids]))
            log(
                f"Incremental: {len(updated_ids)} tickets cap nhat, "
                f"{len(new_ids)} ticket moi tao chua co trong CSV, "
                f"{len(ids_to_fetch)} IDs can tai"
            )

        ids_to_fetch = list(dict.fromkeys(
            str(ticket_id) for ticket_id in ids_to_fetch
            if ticket_id is not None and str(ticket_id).strip()
        ))

        if not ids_to_fetch:
            if not full_sync and not reconcile:
                log("Khong co ticket moi/cap nhat — ket thuc.")
                updated_df = populate_missing_hdtv_unassigned_since(existing_df, log)
                updated_df = apply_hdtv_wait_metrics(updated_df)
                metric_columns = [
                    HTDV_UNASSIGNED_SINCE_COLUMN,
                    "HTDV Chưa assign",
                    "HTDV Phút chưa assign",
                    "HTDV Khung chưa assign",
                ]
                metrics_changed = any(
                    column not in existing_df.columns
                    or not existing_df[column].fillna("").astype(str).reset_index(drop=True).equals(
                        updated_df[column].fillna("").astype(str).reset_index(drop=True)
                    )
                    for column in metric_columns
                )
                if metrics_changed:
                    save_csv_atomically(updated_df, OUTPUT)
                    today = datetime.now().strftime("%Y%m%d")
                    month_dir = datetime.now().strftime("%Y_%m")
                    archive_dir = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
                    os.makedirs(archive_dir, exist_ok=True)
                    save_csv_atomically(
                        updated_df,
                        os.path.join(archive_dir, f"sdp_data_{today}.csv"),
                    )
                save_last_sync_time(sync_started_ms)
                refresh_powerbi(log, data_changed=metrics_changed)
                return True
            log("Khong co ticket detail moi; tiep tuc cap nhat snapshot hien tai.")

        new_rows = []
        failed_ids = set()
        failed_history_ids = set()
        transfer_histories_fetched = 0

        for i, ticket_id in enumerate(ids_to_fetch, 1):
            try:
                detail = get_ticket_detail(ticket_id, log)
                if detail is not None:
                    row = flatten(detail)
                    try:
                        history = get_ticket_history(ticket_id, log)
                        row.update(find_first_hdtv_transfer(
                            history,
                            row.get("Group"),
                            row.get("Technician"),
                            safe_get(detail, "created_by", "name"),
                            safe_get(detail, "created_by", "email_id"),
                            row.get("Created Time"),
                        ))
                        row[HTDV_UNASSIGNED_SINCE_COLUMN] = find_hdtv_unassigned_since(
                            history,
                            row.get("Created Time"),
                            row.get("Group"),
                            row.get("Technician"),
                        )
                        transfer_histories_fetched += 1
                    except Exception as exc:
                        failed_history_ids.add(ticket_id)
                        log(f"    Khong tai duoc Activity history ticket {ticket_id}: {exc}")
                        row = None

                    if row is not None:
                        previous = previous_records.get(ticket_id, {})
                        for column in TRANSFER_COLUMNS:
                            if _is_blank(row.get(column)) and not _is_blank(previous.get(column)):
                                row[column] = previous[column]
                        if (
                            _is_current_hdtv_unassigned(row)
                            and _is_blank(row.get(HTDV_UNASSIGNED_SINCE_COLUMN))
                            and not _is_blank(previous.get(HTDV_UNASSIGNED_SINCE_COLUMN))
                        ):
                            row[HTDV_UNASSIGNED_SINCE_COLUMN] = previous[
                                HTDV_UNASSIGNED_SINCE_COLUMN
                            ]
                        new_rows.append(row)
            except Exception as exc:
                failed_ids.add(ticket_id)
                log(f"    Khong tai duoc ticket {ticket_id}: {exc}")

            if i % 50 == 0:
                log(f"  Da xu ly {i}/{len(ids_to_fetch)} tickets...")
            time.sleep(0.5)

        log(
            f"Detail thanh cong: {len(new_rows)} | Detail loi: {len(failed_ids)} "
            f"| History thanh cong: {transfer_histories_fetched} "
            f"| History loi: {len(failed_history_ids)}"
        )

        if failed_ids or failed_history_ids:
            all_failed_ids = failed_ids | failed_history_ids
            sample_ids = ", ".join(sorted(all_failed_ids)[:20])
            raise RuntimeError(
                f"Sync chua day du: {len(failed_ids)} ticket detail loi, "
                f"{len(failed_history_ids)} history loi ({sample_ids}). "
                "Khong ghi CSV va khong cap nhat moc sync."
            )

        new_df = pd.DataFrame(new_rows, columns=list(flatten({}).keys()))

        if not existing_df.empty:
            existing_df = existing_df.drop(
                columns=[c for c in OLD_COLS if c in existing_df.columns]
            )
            combined = pd.concat([existing_df, new_df], ignore_index=True)
        else:
            combined = new_df

        combined["Request ID"] = pd.to_numeric(
            combined["Request ID"], errors="coerce"
        )
        if combined["Request ID"].isna().any():
            raise RuntimeError("Co ban ghi khong co Request ID hop le; khong ghi CSV.")
        combined["Request ID"] = combined["Request ID"].astype("Int64")
        combined = combined.drop_duplicates(subset=["Request ID"], keep="last")
        combined = combined.sort_values(
            "Request ID", ascending=False
        ).reset_index(drop=True)
        combined = populate_missing_hdtv_unassigned_since(combined, log)
        combined = apply_hdtv_wait_metrics(combined)

        save_csv_atomically(combined, OUTPUT)

        if reconcile:
            save_reconcile_checkpoint(
                checkpoint_ids, checkpoint_index + len(ids_to_fetch)
            )

        today     = datetime.now().strftime("%Y%m%d")
        month_dir = datetime.now().strftime("%Y_%m")
        archive   = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
        os.makedirs(archive, exist_ok=True)
        archive_path = os.path.join(archive, f"sdp_data_{today}.csv")
        save_csv_atomically(combined, archive_path)

        save_last_sync_time(sync_started_ms)

        log(f"Da luu {len(combined)} ban ghi → {OUTPUT}")
        log(f"Da luu ban sao → {archive_path}")

        refresh_powerbi(log, data_changed=True)

        log("=" * 50)
        return True

    finally:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)


def _load_history_checkpoint(ticket_ids):
    if not os.path.exists(HISTORY_CHECKPOINT_FILE):
        os.makedirs(os.path.dirname(HISTORY_CHECKPOINT_FILE), exist_ok=True)
        metadata = {
            "kind": "meta",
            "schema": 2,
            "records_total": len(ticket_ids),
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }
        with open(HISTORY_CHECKPOINT_FILE, "w", encoding="utf-8") as checkpoint:
            checkpoint.write(json.dumps(metadata, ensure_ascii=False) + "\n")
        return {}

    with open(HISTORY_CHECKPOINT_FILE, "r", encoding="utf-8") as checkpoint:
        lines = checkpoint.readlines()
    if not lines:
        raise RuntimeError("History backfill checkpoint is empty")

    metadata = json.loads(lines[0])
    if metadata.get("kind") != "meta" or metadata.get("schema") != 2:
        raise RuntimeError("History backfill checkpoint schema mismatch")

    processed = {}
    valid_lines = [lines[0]]
    for line_number, line in enumerate(lines[1:], start=2):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if line_number == len(lines) and not line.endswith("\n"):
                break
            raise RuntimeError(f"Invalid history checkpoint record at line {line_number}")
        if record.get("kind") == "record" and record.get("id") is not None:
            ticket_id = str(record["id"]).strip()
            processed[ticket_id] = record
            valid_lines.append(line)

    if len(valid_lines) != len(lines):
        temporary_path = f"{HISTORY_CHECKPOINT_FILE}.tmp"
        with open(temporary_path, "w", encoding="utf-8") as checkpoint:
            checkpoint.writelines(valid_lines)
        os.replace(temporary_path, HISTORY_CHECKPOINT_FILE)
    return processed


def backfill_history():
    if not _acquire_lock():
        return False

    try:
        if not os.path.isfile(OUTPUT):
            raise RuntimeError("CSV snapshot is missing; cannot backfill history")

        existing_df = pd.read_csv(OUTPUT, dtype=str, keep_default_na=False)
        if "Request ID" not in existing_df.columns:
            raise RuntimeError("CSV is missing the Request ID column")
        for column in TRANSFER_COLUMNS:
            if column not in existing_df.columns:
                existing_df[column] = ""

        ticket_ids = list(dict.fromkeys(
            str(ticket_id).strip()
            for ticket_id in existing_df["Request ID"]
            if not _is_blank(ticket_id)
        ))
        existing_records = {
            str(record.get("Request ID", "")).strip(): record
            for record in existing_df.to_dict("records")
            if not _is_blank(record.get("Request ID"))
        }
        processed = _load_history_checkpoint(ticket_ids)
        missing_ids = [
            ticket_id for ticket_id in ticket_ids
            if (
                ticket_id not in processed
                or processed[ticket_id].get("history_error")
                or not all(column in processed[ticket_id] for column in TRANSFER_COLUMNS)
                or (
                    str(existing_records.get(ticket_id, {}).get("Group") or "")
                    .strip()
                    .upper() in HTDV_GROUPS
                    and all(
                        _is_blank(existing_records.get(ticket_id, {}).get(column))
                        for column in TRANSFER_COLUMNS
                    )
                )
            )
        ]
        log(
            f"History backfill: {len(ticket_ids)} ticket, "
            f"{len(ticket_ids) - len(missing_ids)} da co checkpoint, "
            f"{len(missing_ids)} can truy van"
        )

        history_errors = set()
        with open(HISTORY_CHECKPOINT_FILE, "a", encoding="utf-8") as checkpoint:
            for index, ticket_id in enumerate(missing_ids, 1):
                previous_record = processed.get(ticket_id, {})
                try:
                    current_record = existing_records.get(ticket_id, {})
                    transfer = find_first_hdtv_transfer(
                        get_ticket_history(ticket_id, log),
                        current_record.get("Group"),
                        current_record.get("Technician"),
                        current_record.get("Created By"),
                        None,
                        current_record.get("Created Time"),
                    )
                    record = {
                        **previous_record,
                        "kind": "record",
                        "id": ticket_id,
                        **transfer,
                    }
                    record.pop("history_error", None)
                except Exception as exc:
                    history_errors.add(ticket_id)
                    record = {
                        **previous_record,
                        "kind": "record",
                        "id": ticket_id,
                        "history_error": str(exc),
                    }
                    log(f"  History backfill loi ticket {ticket_id}: {exc}")

                checkpoint.write(json.dumps(record, ensure_ascii=False) + "\n")
                processed[ticket_id] = record
                if index % 100 == 0:
                    checkpoint.flush()
                    os.fsync(checkpoint.fileno())
                    log(f"  History backfill: {index}/{len(missing_ids)} ticket")
                time.sleep(0.5)

            checkpoint.flush()
            os.fsync(checkpoint.fileno())

        filled_fields = 0
        for row_index, row in existing_df.iterrows():
            ticket_id = str(row["Request ID"]).strip()
            record = processed.get(ticket_id, {})
            if record.get("history_error"):
                continue
            for column in TRANSFER_COLUMNS:
                value = record.get(column)
                if _is_blank(row[column]) and not _is_blank(value):
                    existing_df.at[row_index, column] = value
                    filled_fields += 1

        if filled_fields:
            backup_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            month_dir = datetime.now().strftime("%Y_%m")
            archive_dir = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
            os.makedirs(archive_dir, exist_ok=True)
            backup_path = os.path.join(
                archive_dir, f"sdp_data_before_history_backfill_{backup_stamp}.csv"
            )
            shutil.copy2(OUTPUT, backup_path)
            save_csv_atomically(existing_df, OUTPUT)
            archive_path = os.path.join(
                archive_dir, f"sdp_data_history_backfill_{backup_stamp}.csv"
            )
            save_csv_atomically(existing_df, archive_path)
            log(f"Backup truoc backfill: {backup_path}")
        refresh_powerbi(log, data_changed=bool(filled_fields))

        successful_history = sum(
            ticket_id in processed and not processed[ticket_id].get("history_error")
            for ticket_id in ticket_ids
        )
        history_errors.update(
            ticket_id for ticket_id in ticket_ids
            if processed.get(ticket_id, {}).get("history_error")
        )
        log(
            f"History backfill xong: {successful_history}/{len(ticket_ids)} history "
            f"thanh cong, {len(history_errors)} loi, {filled_fields} truong duoc dien"
        )
        return not history_errors
    finally:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)


# -------------------------------------------------------
# KHOI DONG
# -------------------------------------------------------
def _scheduled_fetch():
    try:
        if fetch_all():
            fetch_all(reconcile=True)
    except Exception as exc:
        log(f"Sync theo lich that bai: {exc}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Dong bo du lieu SDP")
    parser.add_argument("--run-once", action="store_true", help="Chay mot lan roi thoat")
    parser.add_argument("--full-sync", action="store_true", help="Tai va tao lai snapshot toan bo")
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="Lam moi ticket dang mo va ticket vua cap nhat",
    )
    parser.add_argument(
        "--backfill-history",
        action="store_true",
        help="Resume missing HTDV transfer history from the CSV checkpoint",
    )
    parser.add_argument(
        "--reconcile-ids",
        action="store_true",
        help="Compare the CSV ticket IDs against the complete SDP ID list",
    )
    parser.add_argument(
        "--notify-start",
        action="store_true",
        help="Show a Windows notification when a scheduled sync starts",
    )
    args = parser.parse_args(argv)

    if args.backfill_history:
        return 0 if backfill_history() else 1
    if args.reconcile_ids:
        return 0 if reconcile_ids() else 1

    if args.run_once or args.full_sync or args.reconcile:
        fetch_all(
            full_sync=args.full_sync,
            reconcile=args.reconcile,
            notify_start=args.notify_start,
        )
        return 0

    if not os.path.exists(OUTPUT):
        log("Chua co file CSV - bat dau FULL SYNC...")
        fetch_all(full_sync=True)
    else:
        fetch_all(full_sync=False)

    schedule.every(2).minutes.do(_scheduled_fetch)

    log("Scheduler dang chay:")
    log("  - Incremental moi 2 phut, uu tien truoc reconciliation")
    log(f"  - Reconciliation {RECONCILE_BATCH_SIZE} ticket dang mo moi chu ky")
    log("Nhan Ctrl+C de dung.")

    try:
        while True:
            schedule.run_pending()
            time.sleep(1)
    except KeyboardInterrupt:
        log("Da dung scheduler theo yeu cau.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

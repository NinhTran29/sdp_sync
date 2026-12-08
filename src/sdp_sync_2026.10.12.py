# trước khi chạy backfill để cập nhật 6 trường dành riêng cho bộ phận HTDV
import argparse
import hashlib
import json
import pandas as pd
import time
import os
import schedule
from datetime import datetime
from pathlib import Path
from config import (
    OUTPUT,
    LOG_FILE,
    TIME_FILE,
    LOCK_FILE,
    SYNC_STATUS_FILE,
    CLASSIFICATION_BACKFILL_FILE,
)
from utils.api_helper import get_all_ids, get_ticket_detail, get_ticket_history, get_updated_ids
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
HTDV_WAIT_THRESHOLDS_MINUTES = (10, 20, 30, 40, 50)
TRANSFER_COLUMNS = [
    "Người chuyển từ HTDV",
    "Email người chuyển từ HTDV",
    "Thời điểm chuyển từ HTDV",
    "Nhóm HTDV ban đầu",
    "Đơn vị nhận xử lý",
    "Technician được gán khi chuyển",
]
_LOCK_HANDLE = None

def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def safe_get(obj, *keys):
    for key in keys:
        if obj is None or not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def find_first_hdtv_transfer(histories):
    transfers = []
    for history in histories:
        group_change = next(
            (
                change
                for change in history.get("diff") or []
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

        actor = history.get("by") or {}
        technician = next(
            (
                change.get("current_value")
                for change in history.get("diff") or []
                if str(change.get("field", "")).strip().casefold() == "technician"
            ),
            None,
        )
        time_info = history.get("time") or {}
        try:
            timestamp = int(time_info.get("value", 0))
        except (TypeError, ValueError):
            timestamp = 0

        transfers.append((timestamp, {
            "Người chuyển từ HTDV": actor.get("name"),
            "Email người chuyển từ HTDV": actor.get("email_id"),
            "Thời điểm chuyển từ HTDV": time_info.get("display_value"),
            "Nhóm HTDV ban đầu": previous_group,
            "Đơn vị nhận xử lý": current_group,
            "Technician được gán khi chuyển": technician,
        }))

    if not transfers:
        return dict.fromkeys(TRANSFER_COLUMNS)
    return min(transfers, key=lambda item: item[0])[1]


def apply_hdtv_wait_metrics(df, now=None):
    result = df.copy()
    current_time = pd.Timestamp.now() if now is None else pd.Timestamp(now)

    groups = result.get("Group", pd.Series("", index=result.index))
    technicians = result.get("Technician", pd.Series("", index=result.index))
    created_times = result.get("Created Time", pd.Series(None, index=result.index))

    group_is_hdtv = groups.fillna("").astype(str).str.strip().str.upper().isin(HTDV_GROUPS)
    technician_is_empty = technicians.fillna("").astype(str).str.strip().str.casefold().isin(
        {"", "none", "nan", "null"}
    )
    is_unassigned = group_is_hdtv & technician_is_empty
    created_at = pd.to_datetime(created_times, errors="coerce")
    age_minutes = ((current_time - created_at).dt.total_seconds() / 60).fillna(-1)

    result["HTDV Chưa assign"] = is_unassigned.map({True: "TRUE", False: "FALSE"})
    counts = {"unassigned": int(is_unassigned.sum())}
    for threshold in HTDV_WAIT_THRESHOLDS_MINUTES:
        column = f"HTDV Chưa assign >= {threshold} phút"
        reached_threshold = is_unassigned & age_minutes.ge(threshold)
        result[column] = reached_threshold.map({True: "TRUE", False: "FALSE"})
        counts[threshold] = int(reached_threshold.sum())

    return result, counts


def record_hdtv_wait_counts(run_status, counts):
    run_status["hdtv_unassigned_count"] = counts["unassigned"]
    run_status["hdtv_unassigned_threshold_counts"] = {
        str(threshold): counts[threshold]
        for threshold in HTDV_WAIT_THRESHOLDS_MINUTES
    }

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
        "Phân loại":                safe_get(r, "udf_fields", "udf_pick_2703"),
        "Phân loại chi tiết":       safe_get(r, "udf_fields", "udf_pick_2704"),
        "Lý do Onhold":             safe_get(r, "udf_fields", "udf_pick_4504"),
        "Issue trùng lặp":          safe_get(r, "udf_fields", "udf_pick_2714"),
        "Trạng thái theo 5249":     safe_get(r, "udf_fields", "udf_pick_2712"),
        "Đơn vị khách hàng cấp 1": safe_get(r, "udf_fields", "udf_pick_2706"),
        "Đơn vị khách hàng cấp 2": safe_get(r, "udf_fields", "udf_pick_2707"),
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


def save_run_status(status):
    temporary_path = f"{SYNC_STATUS_FILE}.tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=2)
        os.replace(temporary_path, SYNC_STATUS_FILE)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def _finish_run_status(status, outcome, started_at, error=None):
    finished_at = datetime.now()
    status["status"] = outcome
    status["finished_at"] = finished_at.astimezone().isoformat(timespec="seconds")
    status["duration_seconds"] = round((finished_at - started_at).total_seconds(), 1)
    if error is not None:
        status["error"] = str(error)
    save_run_status(status)


def print_run_status():
    try:
        with open(SYNC_STATUS_FILE, "r", encoding="utf-8") as f:
            status = json.load(f)
    except (OSError, ValueError):
        print(f"Chua co trang thai sync: {SYNC_STATUS_FILE}")
        return

    print(f"Trang thai: {status.get('status', 'unknown')}")
    print(f"Che do: {status.get('mode', 'unknown')}")
    print(f"Bat dau: {status.get('started_at', 'unknown')}")
    print(f"Ket thuc: {status.get('finished_at', 'dang chay/chua co')}")
    print(f"Thoi gian (giay): {status.get('duration_seconds', 'dang chay/chua co')}")
    print(f"ID ServiceDesk quet: {status.get('api_ids_scanned', 'khong ap dung')}")
    print(f"Ticket detail duoc yeu cau: {status.get('details_requested', 0)}")
    print(f"Detail nhan duoc: {status.get('details_fetched', 0)}")
    print(f"Ticket detail tra 404: {status.get('details_not_found', 0)}")
    print(f"Detail loi: {status.get('details_failed', 0)}")
    print(f"Activity log da tai: {status.get('transfer_history_fetched', 0)}")
    print(f"Ticket co chuyen tu HTDV: {status.get('hdtv_transfers_found', 0)}")
    if "hdtv_unassigned_count" in status:
        print(f"Ticket chua assign trong HTDV: {status['hdtv_unassigned_count']}")
        thresholds = status.get("hdtv_unassigned_threshold_counts", {})
        for threshold in HTDV_WAIT_THRESHOLDS_MINUTES:
            print(f"Chua assign >= {threshold} phut: {thresholds.get(str(threshold), 0)}")
    if status.get("mode") in {"classification_backfill", "ticket_fields_backfill"}:
        print(
            f"Backfill: {status.get('records_processed', 0)}"
            f"/{status.get('records_total', 0)} tickets"
        )
    print(f"So dong CSV: {status.get('csv_rows_before', '?')} -> {status.get('csv_rows_after', '?')}")
    if status.get("error"):
        print(f"Loi: {status['error']}")


def save_csv_atomically(df, path):
    temporary_path = f"{path}.tmp"
    try:
        save_to_csv(df, temporary_path)
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def _file_digest(path):
    if not os.path.isfile(path):
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prune_stale_ids(df, valid_ids):
    if df.empty:
        return df
    valid_ids = {str(ticket_id).strip() for ticket_id in valid_ids if str(ticket_id).strip()}
    if not valid_ids:
        return df.iloc[0:0].copy()
    df = df.copy()
    df["Request ID"] = pd.to_numeric(df["Request ID"], errors="coerce")
    df = df[df["Request ID"].notna()].copy()
    df["Request ID"] = df["Request ID"].astype("Int64")
    df = df[df["Request ID"].astype(str).isin(valid_ids)].copy()
    return df.reset_index(drop=True)


def _acquire_lock():
    global _LOCK_HANDLE
    if _LOCK_HANDLE is not None:
        return False

    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    handle = None
    try:
        descriptor = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o666)
        handle = os.fdopen(descriptor, "r+b", buffering=0)
        handle.seek(0)
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)

        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        handle.seek(0)
        handle.write(str(os.getpid()).encode("ascii").ljust(64, b"\0"))
        handle.flush()
        _LOCK_HANDLE = handle
        return True
    except OSError:
        if handle is not None:
            handle.close()
        log("Co tien trinh khac dang giu sync lock — bo qua lan nay")
        return False


def _release_lock():
    global _LOCK_HANDLE
    if _LOCK_HANDLE is None:
        return

    handle = _LOCK_HANDLE
    _LOCK_HANDLE = None
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()

# -------------------------------------------------------
# HAM CHINH
# -------------------------------------------------------
def fetch_all(full_sync=False, reconcile=False):
    if not _acquire_lock():
        return False

    started_at = datetime.now()
    mode = "full_sync" if full_sync else "reconcile" if reconcile else "incremental"
    run_status = {
        "status": "running",
        "mode": mode,
        "started_at": started_at.astimezone().isoformat(timespec="seconds"),
        "api_ids_scanned": None,
        "details_requested": 0,
        "details_fetched": 0,
        "details_not_found": 0,
        "details_failed": 0,
        "transfer_history_requested": 0,
        "transfer_history_fetched": 0,
        "transfer_history_unavailable": 0,
        "hdtv_transfers_found": 0,
        "csv_rows_before": None,
        "csv_rows_after": None,
        "csv_changed": False,
    }

    try:
        save_run_status(run_status)
        if full_sync and reconcile:
            raise ValueError("FULL SYNC and ID reconciliation cannot run together")
        if reconcile and not os.path.exists(OUTPUT):
            raise RuntimeError("CSV snapshot is missing; run --full-sync manually to rebuild it")

        log("=" * 50)
        log(f"Bat dau {mode.upper()}...")
        sync_started_ms = int(datetime.now().timestamp() * 1000)
        previous_digest = _file_digest(OUTPUT)

        existing_df = pd.DataFrame()
        if os.path.exists(OUTPUT) and not full_sync:
            existing_df = pd.read_csv(OUTPUT, dtype=str)
            log(f"Doc du lieu cu: {len(existing_df)} ban ghi")
            run_status["csv_rows_before"] = len(existing_df)
            if "Request ID" not in existing_df.columns and "id" in existing_df.columns:
                existing_df = existing_df.rename(columns={"id": "Request ID"})

        if full_sync:
            ids_to_fetch = get_all_ids(log)
            run_status["api_ids_scanned"] = len(ids_to_fetch)
            log(f"Full sync: {len(ids_to_fetch)} IDs tu API")
        elif reconcile:
            current_ids = get_all_ids(log)
            current_ids = list(dict.fromkeys(
                str(ticket_id).strip() for ticket_id in current_ids
                if ticket_id is not None and str(ticket_id).strip()
            ))
            if not current_ids and not existing_df.empty:
                raise RuntimeError("API returned no ticket IDs; keeping the existing CSV snapshot")
            run_status["api_ids_scanned"] = len(current_ids)
            existing_ids = set()
            if "Request ID" in existing_df.columns:
                existing_ids = {
                    str(ticket_id).strip()
                    for ticket_id in existing_df["Request ID"].dropna()
                    if str(ticket_id).strip()
                }
            ids_to_fetch = [ticket_id for ticket_id in current_ids if ticket_id not in existing_ids]
            log(
                f"ID reconciliation: {len(current_ids)} IDs hien tai, "
                f"{len(ids_to_fetch)} ticket moi can tai detail"
            )
            run_status["tickets_new"] = len(ids_to_fetch)
            run_status["tickets_removed"] = len(existing_ids - set(current_ids))
        else:
            since_ms = load_last_sync_time()
            try:
                ids_to_fetch = get_updated_ids(since_ms, log)
            except Exception as exc:
                raise RuntimeError(
                    f"Incremental query failed; keeping CSV and sync cursor unchanged: {exc}"
                ) from exc
            log(f"Incremental: {len(ids_to_fetch)} tickets moi/cap nhat")

        ids_to_fetch = list(dict.fromkeys(
            str(ticket_id) for ticket_id in ids_to_fetch
            if ticket_id is not None and str(ticket_id).strip()
        ))
        run_status["details_requested"] = len(ids_to_fetch)

        if not ids_to_fetch:
            if not full_sync and not reconcile:
                log("Khong co ticket moi/cap nhat — ket thuc.")
                updated_df, wait_counts = apply_hdtv_wait_metrics(existing_df)
                metric_columns = [
                    "HTDV Chưa assign",
                    *(f"HTDV Chưa assign >= {minute} phút" for minute in HTDV_WAIT_THRESHOLDS_MINUTES),
                ]
                metrics_changed = any(
                    column not in existing_df.columns
                    or not existing_df[column].fillna("").astype(str).reset_index(drop=True).equals(
                        updated_df[column].astype(str).reset_index(drop=True)
                    )
                    for column in metric_columns
                )
                if metrics_changed:
                    save_csv_atomically(updated_df, OUTPUT)
                    today = datetime.now().strftime("%Y%m%d")
                    month_dir = datetime.now().strftime("%Y_%m")
                    archive_dir = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
                    os.makedirs(archive_dir, exist_ok=True)
                    archive_path = os.path.join(archive_dir, f"sdp_data_{today}.csv")
                    save_csv_atomically(updated_df, archive_path)
                record_hdtv_wait_counts(run_status, wait_counts)
                save_last_sync_time(sync_started_ms)
                run_status["csv_changed"] = previous_digest != _file_digest(OUTPUT)
                refresh_powerbi(log, data_changed=run_status["csv_changed"])
                run_status["csv_rows_after"] = run_status["csv_rows_before"]
                _finish_run_status(run_status, "success", started_at)
                return True
            log("API khong tra ve ticket nao; se tao snapshot rong.")

        new_rows = []
        failed_ids = set()
        not_found_ids = set()
        transfer_histories_fetched = 0
        transfer_history_failed_ids = set()

        for i, ticket_id in enumerate(ids_to_fetch, 1):
            try:
                detail = get_ticket_detail(ticket_id, log)
            except Exception as exc:
                failed_ids.add(ticket_id)
                log(f"    Khong tai duoc ticket {ticket_id}: {exc}")
                detail = None

            if ticket_id not in failed_ids and detail is None:
                not_found_ids.add(ticket_id)
            elif ticket_id not in failed_ids:
                row = flatten(detail)
                try:
                    history = get_ticket_history(ticket_id, log)
                    transfer_histories_fetched += 1
                    row.update(find_first_hdtv_transfer(history))
                except Exception as exc:
                    transfer_history_failed_ids.add(ticket_id)
                    log(f"    Khong doc duoc Activity log ticket {ticket_id}: {exc}")
                    previous = existing_df.loc[
                        existing_df["Request ID"].astype(str).str.strip().eq(ticket_id)
                    ] if "Request ID" in existing_df.columns else pd.DataFrame()
                    if not previous.empty:
                        for column in TRANSFER_COLUMNS:
                            if column in previous.columns:
                                row[column] = previous.iloc[-1][column]
                new_rows.append(row)

            if i % 50 == 0:
                log(f"  Da xu ly {i}/{len(ids_to_fetch)} tickets...")
            time.sleep(0.5)

        log(
            f"Detail nhan duoc: {len(new_rows)} | 404: {len(not_found_ids)} "
            f"| That bai: {len(failed_ids)}"
        )
        run_status["details_fetched"] = len(new_rows)
        run_status["details_not_found"] = len(not_found_ids)
        run_status["details_failed"] = len(failed_ids)
        run_status["transfer_history_requested"] = len(new_rows)
        run_status["transfer_history_fetched"] = transfer_histories_fetched
        run_status["transfer_history_unavailable"] = len(transfer_history_failed_ids)
        run_status["hdtv_transfers_found"] = sum(
            bool(row.get("Người chuyển từ HTDV")) for row in new_rows
        )

        if failed_ids:
            sample_ids = ", ".join(sorted(failed_ids)[:20])
            raise RuntimeError(
                f"Sync chua day du: {len(failed_ids)} ticket that bai "
                f"({sample_ids}). Khong ghi CSV va khong cap nhat moc sync."
            )

        new_df = pd.DataFrame(new_rows, columns=list(flatten({}).keys()))

        if not existing_df.empty:
            existing_df = existing_df.drop(
                columns=[c for c in OLD_COLS if c in existing_df.columns]
            )
            combined = pd.concat([existing_df, new_df], ignore_index=True)
        else:
            combined = new_df

        if reconcile:
            combined = prune_stale_ids(combined, current_ids)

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
        combined, wait_counts = apply_hdtv_wait_metrics(combined)
        record_hdtv_wait_counts(run_status, wait_counts)

        save_csv_atomically(combined, OUTPUT)
        run_status["csv_rows_after"] = len(combined)
        run_status["csv_changed"] = previous_digest != _file_digest(OUTPUT)

        today     = datetime.now().strftime("%Y%m%d")
        month_dir = datetime.now().strftime("%Y_%m")
        archive   = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
        os.makedirs(archive, exist_ok=True)
        archive_path = os.path.join(archive, f"sdp_data_{today}.csv")
        save_csv_atomically(combined, archive_path)

        if not reconcile:
            save_last_sync_time(sync_started_ms)

        log(f"Da luu {len(combined)} ban ghi → {OUTPUT}")
        log(f"Da luu ban sao → {archive_path}")

        refresh_powerbi(log, data_changed=run_status["csv_changed"])

        log(
            "SUMMARY: "
            f"mode={mode} api_ids={run_status['api_ids_scanned']} "
            f"detail_requested={run_status['details_requested']} "
            f"detail_fetched={run_status['details_fetched']} "
            f"detail_404={run_status['details_not_found']} "
            f"detail_failed={run_status['details_failed']} "
            f"activity_fetched={run_status['transfer_history_fetched']} "
            f"hdtv_transfers={run_status['hdtv_transfers_found']} "
            f"rows={run_status['csv_rows_before']}->{run_status['csv_rows_after']} "
            f"csv_changed={run_status['csv_changed']}"
        )

        log("=" * 50)
        _finish_run_status(run_status, "success", started_at)
        log("=" * 50)
        return True

    except Exception as exc:
        _finish_run_status(run_status, "failed", started_at, exc)
        raise
    finally:
        _release_lock()


def _load_classification_checkpoint(source_digest, ticket_ids):
    checkpoint_path = Path(CLASSIFICATION_BACKFILL_FILE)
    if not checkpoint_path.exists():
        metadata = {
            "kind": "meta",
            "schema": 2,
            "source_digest": source_digest,
            "records_total": len(ticket_ids),
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }
        with open(checkpoint_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(metadata) + "\n")
        return {}

    with open(checkpoint_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    if not lines:
        raise RuntimeError("Classification backfill checkpoint is empty")

    metadata = json.loads(lines[0])
    if metadata.get("kind") != "meta" or metadata.get("schema") != 2:
        raise RuntimeError(
            "Backfill checkpoint schema mismatch; move the checkpoint aside before restarting"
        )

    processed = {}
    valid_record_lines = []
    for line_number, line in enumerate(lines[1:], start=2):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if line_number == len(lines) and not line.endswith("\n"):
                break
            raise RuntimeError(f"Invalid backfill checkpoint record at line {line_number}")
        if record.get("kind") == "record":
            processed[str(record["id"])] = record
            valid_record_lines.append(line)

    if metadata.get("source_digest") != source_digest:
        current_ids = {str(ticket_id).strip() for ticket_id in ticket_ids}
        removed_ids = set(processed) - current_ids
        if removed_ids:
            log(
                f"Checkpoint contains {len(removed_ids)} tickets no longer in CSV; "
                "their cached results will be ignored"
            )
        metadata["source_digest"] = source_digest
        metadata["records_total"] = len(ticket_ids)
        metadata.setdefault(
            "started_at",
            datetime.fromtimestamp(checkpoint_path.stat().st_ctime).isoformat(timespec="seconds"),
        )
        temporary_path = f"{checkpoint_path}.tmp"
        with open(temporary_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(metadata) + "\n")
            f.writelines(valid_record_lines)
        os.replace(temporary_path, checkpoint_path)
        log("CSV changed since backfill started; rebased checkpoint to the current CSV")
    return processed


def backfill_classification():
    while not _acquire_lock():
        log("Classification backfill waiting for another sync to release the lock")
        time.sleep(10)

    started_at = datetime.now()
    run_status = {
        "status": "running",
        "mode": "ticket_fields_backfill",
        "started_at": started_at.astimezone().isoformat(timespec="seconds"),
        "records_total": 0,
        "records_processed": 0,
        "details_not_found": 0,
        "transfer_history_fetched": 0,
        "transfer_history_unavailable": 0,
        "hdtv_transfers_found": 0,
        "csv_rows_before": None,
        "csv_rows_after": None,
        "csv_changed": False,
    }

    try:
        save_run_status(run_status)
        if not os.path.isfile(OUTPUT):
            raise RuntimeError("CSV snapshot is missing; cannot backfill classification fields")

        source_digest = _file_digest(OUTPUT)
        existing_df = pd.read_csv(OUTPUT, dtype=str, keep_default_na=False)
        required_columns = {"Request ID", "Phân loại", "Phân loại chi tiết"}
        missing_columns = required_columns - set(existing_df.columns)
        if missing_columns:
            raise RuntimeError(f"CSV is missing required columns: {sorted(missing_columns)}")

        ticket_ids = list(dict.fromkeys(
            str(ticket_id).strip()
            for ticket_id in existing_df["Request ID"]
            if str(ticket_id).strip()
        ))
        processed = _load_classification_checkpoint(source_digest, ticket_ids)
        run_status["records_total"] = len(ticket_ids)
        run_status["records_processed"] = sum(ticket_id in processed for ticket_id in ticket_ids)
        run_status["csv_rows_before"] = len(existing_df)
        save_run_status(run_status)
        log(
            f"Classification backfill: {run_status['records_processed']}/{len(ticket_ids)} "
            "records already checkpointed"
        )

        with open(CLASSIFICATION_BACKFILL_FILE, "a", encoding="utf-8") as checkpoint:
            for ticket_id in ticket_ids:
                if ticket_id in processed and not processed[ticket_id].get("history_error"):
                    continue
                if len(processed) % 50 == 0:
                    log(
                        f"Backfill working on ticket {ticket_id}; "
                        f"checkpointed {len(processed)}/{len(ticket_ids)}"
                    )
                try:
                    ticket = get_ticket_detail(ticket_id, log)
                except Exception as exc:
                    raise RuntimeError(
                        f"Backfill paused at ticket {ticket_id}; rerun to resume: {exc}"
                    ) from exc

                history_error = None
                if ticket is not None:
                    try:
                        history = get_ticket_history(ticket_id, log)
                    except Exception as exc:
                        history = []
                        history_error = str(exc)
                        log(
                            f"  Khong doc duoc Activity log ticket {ticket_id}; "
                            f"backfill tiep tuc va se thu lai sau: {exc}"
                        )
                else:
                    history = []

                udf_fields = (ticket or {}).get("udf_fields") or {}
                transfer = find_first_hdtv_transfer(history)
                record = {
                    "kind": "record",
                    "id": ticket_id,
                    "category": udf_fields.get("udf_pick_2703"),
                    "detail": udf_fields.get("udf_pick_2704"),
                    "not_found": ticket is None,
                }
                record.update(transfer)
                if history_error:
                    record["history_error"] = history_error
                checkpoint.write(json.dumps(record, ensure_ascii=False) + "\n")
                processed[ticket_id] = record
                if len(processed) % 100 == 0:
                    checkpoint.flush()
                    os.fsync(checkpoint.fileno())
                    run_status["records_processed"] = len(processed)
                    run_status["details_not_found"] = sum(
                        bool(item.get("not_found")) for item in processed.values()
                    )
                    run_status["transfer_history_fetched"] = sum(
                        not bool(processed[ticket_id].get("not_found"))
                        and not bool(processed[ticket_id].get("history_error"))
                        for ticket_id in ticket_ids
                        if ticket_id in processed
                    )
                    run_status["transfer_history_unavailable"] = sum(
                        bool(processed[ticket_id].get("history_error"))
                        for ticket_id in ticket_ids
                        if ticket_id in processed
                    )
                    run_status["hdtv_transfers_found"] = sum(
                        bool(processed[ticket_id].get("Người chuyển từ HTDV"))
                        for ticket_id in ticket_ids
                        if ticket_id in processed
                    )
                    save_run_status(run_status)
                    log(f"Classification backfill progress: {len(processed)}/{len(ticket_ids)}")
                time.sleep(0.5)

        if any(ticket_id not in processed for ticket_id in ticket_ids):
            raise RuntimeError("Backfill incomplete; CSV was not modified")

        checkpoint_metadata = json.loads(
            Path(CLASSIFICATION_BACKFILL_FILE).open(encoding="utf-8").readline()
        )
        backfill_started_at = pd.Timestamp(checkpoint_metadata["started_at"])
        latest_update = pd.to_datetime(
            existing_df.get("Last Updated Time", pd.Series(None, index=existing_df.index)),
            errors="coerce",
        )
        updated_during_backfill = latest_update.gt(backfill_started_at)
        current_values = existing_df["Request ID"].astype(str).str.strip()

        for column, field in (
            ("Phân loại", "category"),
            ("Phân loại chi tiết", "detail"),
            *((column, column) for column in TRANSFER_COLUMNS),
        ):
            existing_values = existing_df[column] if column in existing_df else pd.Series("", index=existing_df.index)
            backfilled_values = current_values.map(
                lambda ticket_id: processed.get(ticket_id, {}).get(field)
            )
            keep_current = updated_during_backfill | ~current_values.isin(processed)
            if column in TRANSFER_COLUMNS:
                history_unavailable = current_values.map(
                    lambda ticket_id: bool(processed.get(ticket_id, {}).get("history_error"))
                )
                keep_current = keep_current | history_unavailable
            existing_df[column] = backfilled_values.where(~keep_current, existing_values)

        existing_df, wait_counts = apply_hdtv_wait_metrics(existing_df)
        record_hdtv_wait_counts(run_status, wait_counts)

        save_csv_atomically(existing_df, OUTPUT)
        current_records = [processed[ticket_id] for ticket_id in ticket_ids if ticket_id in processed]
        run_status["records_processed"] = len(current_records)
        run_status["details_not_found"] = sum(
            bool(item.get("not_found")) for item in current_records
        )
        run_status["transfer_history_fetched"] = sum(
            not bool(item.get("not_found")) and not bool(item.get("history_error"))
            for item in current_records
        )
        run_status["transfer_history_unavailable"] = sum(
            bool(item.get("history_error")) for item in current_records
        )
        run_status["hdtv_transfers_found"] = sum(
            bool(item.get("Người chuyển từ HTDV")) for item in current_records
        )
        run_status["csv_rows_after"] = len(existing_df)
        run_status["csv_changed"] = source_digest != _file_digest(OUTPUT)

        today = datetime.now().strftime("%Y%m%d")
        month_dir = datetime.now().strftime("%Y_%m")
        archive_dir = os.path.join(os.path.dirname(OUTPUT), "archive", month_dir)
        os.makedirs(archive_dir, exist_ok=True)
        archive_path = os.path.join(archive_dir, f"sdp_data_{today}.csv")
        save_csv_atomically(existing_df, archive_path)

        refresh_powerbi(log, data_changed=run_status["csv_changed"])
        if run_status["transfer_history_unavailable"]:
            _load_classification_checkpoint(_file_digest(OUTPUT), ticket_ids)
            warning = (
                f"Activity history unavailable for "
                f"{run_status['transfer_history_unavailable']} tickets; "
                "checkpoint retained so they can be retried"
            )
            _finish_run_status(run_status, "success_with_warnings", started_at, warning)
        else:
            _finish_run_status(run_status, "success", started_at)
            os.remove(CLASSIFICATION_BACKFILL_FILE)
        log(
            f"Ticket field backfill complete: {len(ticket_ids)} tickets, "
            f"{run_status['hdtv_transfers_found']} HTDV transfers found, "
            f"{run_status['transfer_history_unavailable']} histories unavailable, "
            f"{run_status['details_not_found']} details not found, "
            f"CSV changed={run_status['csv_changed']}"
        )
        return True
    except Exception as exc:
        _finish_run_status(run_status, "failed", started_at, exc)
        raise
    finally:
        _release_lock()

# -------------------------------------------------------
# KHOI DONG
# -------------------------------------------------------
def _scheduled_fetch(full_sync=False, reconcile=False):
    try:
        fetch_all(full_sync=full_sync, reconcile=reconcile)
    except Exception as exc:
        log(f"Sync theo lich that bai: {exc}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Dong bo du lieu SDP")
    parser.add_argument("--run-once", action="store_true", help="Chay mot lan roi thoat")
    parser.add_argument("--full-sync", action="store_true", help="Tai va tao lai snapshot toan bo")
    parser.add_argument("--reconcile", action="store_true", help="Quet ID, xoa ticket cu va tai detail ticket moi")
    parser.add_argument("--status", action="store_true", help="Hien thi ket qua lan sync gan nhat")
    parser.add_argument(
        "--backfill-classification",
        action="store_true",
        help="Backfill classification and HTDV transfer history for the full CSV",
    )
    args = parser.parse_args(argv)

    if args.status:
        print_run_status()
        return 0

    if args.backfill_classification:
        backfill_classification()
        return 0

    if args.full_sync and args.reconcile:
        parser.error("--full-sync and --reconcile cannot be combined")

    if args.run_once or args.full_sync or args.reconcile:
        fetch_all(full_sync=args.full_sync, reconcile=args.reconcile)
        return 0

    if not os.path.exists(OUTPUT):
        log("Chua co file CSV - bat dau FULL SYNC...")
        fetch_all(full_sync=True)
    else:
        fetch_all(full_sync=False)

    schedule.every(2).minutes.do(_scheduled_fetch, full_sync=False)
    schedule.every().day.at("07:30").do(_scheduled_fetch, reconcile=True)

    log("Scheduler dang chay:")
    log("  - Incremental moi 2 phut (chi lay ticket moi/cap nhat)")
    log("  - Doi soat ID moi ngay luc 07:30 (chi tai detail ticket moi)")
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

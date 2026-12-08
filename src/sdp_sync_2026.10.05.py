import argparse
import hashlib
import json
import pandas as pd
import time
import os
import schedule
from datetime import datetime
from config import (
    OUTPUT,
    LOG_FILE,
    TIME_FILE,
    LOCK_FILE,
    SYNC_STATUS_FILE,
)
from utils.api_helper import get_all_ids, get_ticket_detail, get_updated_ids
from utils.csv_helper import parse_sdp_date, save_to_csv
from utils.powerbi_refresh import refresh_powerbi

OLD_COLS = [
    "id", "subject", "short_description", "created_time",
    "status", "priority", "technician", "group", "requester",
    "Phan loai", "Phan loai chi tiet", "Ly do Onhold",
    "Issue trung lap", "Trang thai theo 5249",
    "Don vi KH cap 1", "Don vi KH cap 2", "Short Description",
]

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


def _lock_owner_is_running():
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as f:
            process_id = int(f.read().strip())
        os.kill(process_id, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def _acquire_lock():
    for attempt in range(2):
        try:
            with open(LOCK_FILE, "x", encoding="utf-8") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            if _lock_owner_is_running():
                log("Co tien trinh khac dang chay — bo qua lan nay")
                return False
            log("Phat hien lock cu, dang xoa lock stale...")
            try:
                os.remove(LOCK_FILE)
            except FileNotFoundError:
                continue
    log("Khong the tao lock cho sync")
    return False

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
                save_last_sync_time(sync_started_ms)
                refresh_powerbi(log)
                run_status["csv_rows_after"] = run_status["csv_rows_before"]
                _finish_run_status(run_status, "success", started_at)
                return True
            log("API khong tra ve ticket nao; se tao snapshot rong.")

        new_rows = []
        failed_ids = set()
        not_found_ids = set()

        for i, ticket_id in enumerate(ids_to_fetch, 1):
            try:
                detail = get_ticket_detail(ticket_id, log)
                if detail is not None:
                    new_rows.append(flatten(detail))
                else:
                    not_found_ids.add(ticket_id)
            except Exception as exc:
                failed_ids.add(ticket_id)
                log(f"    Khong tai duoc ticket {ticket_id}: {exc}")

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
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)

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
    args = parser.parse_args(argv)

    if args.status:
        print_run_status()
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

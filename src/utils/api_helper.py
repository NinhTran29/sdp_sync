import json
import time

import requests

from config import PAGE_SIZE, SDP_API_KEY, SDP_API_URL


def _require_api_key():
    if not SDP_API_KEY:
        raise RuntimeError("Missing required environment variable: SDP_API_KEY")
    return SDP_API_KEY


def _retry_delay(response, attempt):
    if response is not None:
        try:
            return max(1, int(response.headers.get("Retry-After", "")))
        except (TypeError, ValueError):
            pass
    return min(5 * (2 ** attempt), 30)


def _get_with_retries(
    url, log, context, params=None, allow_not_found=False, retry_bad_request=False
):
    for attempt in range(5):
        try:
            response = requests.get(
                url,
                headers={"authtoken": _require_api_key()},
                params=params,
                timeout=30,
            )
        except requests.RequestException as exc:
            if attempt == 4:
                raise RuntimeError(f"{context}: het so lan thu: {exc}") from exc
            delay = _retry_delay(None, attempt)
            log(f"  Loi mang {context}: {exc} - thu lai sau {delay} giay")
            time.sleep(delay)
            continue

        if allow_not_found and response.status_code == 404:
            return response
        if response.status_code == 400 and retry_bad_request and attempt < 2:
            delay = 2 * (attempt + 1)
            log(f"  HTTP 400 {context} - thu lai sau {delay} giay")
            time.sleep(delay)
            continue
        if response.status_code == 400 and retry_bad_request:
            raise RuntimeError(
                f"HTTP 400 {context} sau khi retry: {response.text[:500]}"
            )
        if response.status_code == 429 or 500 <= response.status_code < 600:
            if attempt == 4:
                response.raise_for_status()
            delay = _retry_delay(response, attempt)
            log(f"  HTTP {response.status_code} {context} - thu lai sau {delay} giay")
            time.sleep(delay)
            continue
        response.raise_for_status()
        return response

    raise RuntimeError(f"{context}: het so lan thu")


def get_ticket_detail(ticket_id, log):
    url = f"{SDP_API_URL}/{ticket_id}"
    response = _get_with_retries(
        url,
        log,
        f"ticket {ticket_id}",
        allow_not_found=True,
    )
    if response.status_code == 404:
        return None
    detail = response.json().get("request")
    if not isinstance(detail, dict) or not detail.get("id"):
        raise RuntimeError(f"Phan hoi ticket {ticket_id} khong co request/id hop le")
    return detail


def get_ticket_history(ticket_id, log):
    url = f"{SDP_API_URL}/{ticket_id}/history"
    history = []
    seen_entries = set()
    start = 1

    while True:
        input_data = json.dumps({
            "list_info": {"row_count": PAGE_SIZE, "start_index": start}
        })
        response = _get_with_retries(
            url,
            log,
            f"activity history ticket {ticket_id}",
            params={"input_data": input_data},
            retry_bad_request=True,
        )
        data = response.json()
        response_status = data.get("response_status") or {}
        if str(response_status.get("status", "")).casefold() == "failed":
            messages = response_status.get("messages") or []
            detail = "; ".join(
                f"{message.get('status_code')}: {message.get('message')}"
                for message in messages
            )
            raise RuntimeError(
                f"Activity history ticket {ticket_id} API tu choi: {detail or 'unknown error'}"
            )
        page = data.get("history")
        if not isinstance(page, list):
            raise RuntimeError(f"Activity history ticket {ticket_id} khong hop le")
        if not page:
            break

        new_entries = []
        for entry in page:
            entry_key = str(entry.get("id") or json.dumps(entry, sort_keys=True))
            if entry_key not in seen_entries:
                seen_entries.add(entry_key)
                new_entries.append(entry)
        if not new_entries:
            break
        history.extend(new_entries)

        list_info = data.get("list_info") or {}
        has_more = list_info.get("has_more_rows")
        if has_more is not None and str(has_more).strip().casefold() in {"false", "0"}:
            break
        if has_more is None and len(page) < PAGE_SIZE:
            break

        start += len(page)

    return history


def _get_ids_by_timestamp(field, since_ms, log, label):
    log(f"Lay ticket {label} sau: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since_ms / 1000))}")
    all_ids = []
    start, page = 1, 1
    while True:
        input_data = json.dumps({
            "list_info": {
                "row_count": PAGE_SIZE,
                "start_index": start,
                "search_criteria": [{
                    "field": field,
                    "condition": "greater than",
                    "value": str(since_ms),
                }],
            }
        })
        response = _get_with_retries(
            SDP_API_URL,
            log,
            f"trang {label} {page}",
            params={"input_data": input_data},
        )
        data = response.json()

        records = data.get("requests", [])
        if not records:
            break
        all_ids.extend(record.get("id") for record in records)
        has_more = data.get("list_info", {}).get("has_more_rows", False)
        log(f"  Trang {page}: {len(records)} tickets {label} | Tong: {len(all_ids)}")
        if not has_more:
            break
        start += PAGE_SIZE
        page += 1
        time.sleep(1)
    return all_ids


def get_updated_ids(since_ms, log):
    return _get_ids_by_timestamp("last_updated_time", since_ms, log, "cap nhat")


def get_created_ids(since_ms, log):
    return _get_ids_by_timestamp("created_time", since_ms, log, "moi tao")


def get_all_ids(log):
    log("Full Sync: Dang lay toan bo ticket IDs...")
    all_ids = []
    start, page = 1, 1
    while True:
        input_data = json.dumps({
            "list_info": {
                "row_count": PAGE_SIZE,
                "start_index": start,
                "sort_fields": [{"field": "id", "order": "asc"}],
            }
        })
        response = _get_with_retries(
            SDP_API_URL,
            log,
            f"trang full sync {page}",
            params={"input_data": input_data},
        )
        data = response.json()

        records = data.get("requests", [])
        if not records:
            break
        all_ids.extend(record.get("id") for record in records)
        has_more = data.get("list_info", {}).get("has_more_rows", False)
        log(f"  Trang {page}: {len(records)} tickets | Tong: {len(all_ids)} | Con tiep: {has_more}")
        if not has_more:
            break
        start += PAGE_SIZE
        page += 1
        time.sleep(1)
    return all_ids

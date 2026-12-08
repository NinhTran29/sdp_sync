import json
import os
import time
from datetime import datetime

import msal
import requests

from config import (
    PBI_CLIENT_ID,
    PBI_DATASET_NAME,
    PBI_PASSWORD,
    PBI_REFRESH_MIN_INTERVAL_SECONDS,
    PBI_REFRESH_STATE_FILE,
    PBI_TENANT_ID,
    PBI_USERNAME,
)


def _require_config(value, name):
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _get_powerbi_token():
    app = msal.PublicClientApplication(
        _require_config(PBI_CLIENT_ID, "PBI_CLIENT_ID"),
        authority=(
            "https://login.microsoftonline.com/"
            f"{_require_config(PBI_TENANT_ID, 'PBI_TENANT_ID')}"
        ),
    )
    result = app.acquire_token_by_username_password(
        username=_require_config(PBI_USERNAME, "PBI_USERNAME"),
        password=_require_config(PBI_PASSWORD, "PBI_PASSWORD"),
        scopes=["https://analysis.windows.net/powerbi/api/.default"],
    )
    if "access_token" in result:
        return result["access_token"]
    raise RuntimeError(f"Power BI authentication failed: {result.get('error_description', result)}")


def _is_working_hours():
    now = datetime.now()
    return now.weekday() < 5 and 8 <= now.hour < 17


def _read_refresh_state():
    try:
        with open(PBI_REFRESH_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
            return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_refresh_state(state):
    temporary_path = f"{PBI_REFRESH_STATE_FILE}.tmp"
    os.makedirs(os.path.dirname(PBI_REFRESH_STATE_FILE), exist_ok=True)
    try:
        with open(temporary_path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(temporary_path, PBI_REFRESH_STATE_FILE)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def _rate_limit_cooldown(response, state):
    try:
        retry_after = max(1, int(response.headers.get("Retry-After", "120")))
    except (TypeError, ValueError):
        retry_after = 120
    state["cooldown_until_ts"] = time.time() + retry_after
    state["refresh_pending"] = True
    _write_refresh_state(state)
    return retry_after


def _timestamp(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0


def refresh_powerbi(log, data_changed=True):
    state = _read_refresh_state()
    if data_changed:
        state["refresh_pending"] = True
        _write_refresh_state(state)
    elif not state.get("refresh_pending"):
        return

    if not _is_working_hours():
        log("Ngoai gio hanh chinh — Power BI refresh dang cho")
        return

    now = time.time()
    allowed_at = max(
        _timestamp(state.get("cooldown_until_ts")),
        _timestamp(state.get("last_success_ts")) + PBI_REFRESH_MIN_INTERVAL_SECONDS,
    )
    if now < allowed_at:
        log(f"Power BI refresh dang cooldown; thu lai sau {int(allowed_at - now)} giay")
        return

    try:
        token = _get_powerbi_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        response = requests.get(
            "https://api.powerbi.com/v1.0/myorg/datasets",
            headers=headers,
            timeout=30,
        )
        if response.status_code == 429:
            retry_after = _rate_limit_cooldown(response, state)
            log(f"Power BI rate limit; tam dung refresh {retry_after} giay")
            return
        response.raise_for_status()
        datasets = response.json().get("value", [])
        dataset = next(
            (item for item in datasets if item["name"] == PBI_DATASET_NAME),
            None,
        )
        if not dataset:
            log(f"Khong tim thay dataset '{PBI_DATASET_NAME}' — bo qua refresh")
            log(f"Danh sach dataset hien co: {[item['name'] for item in datasets]}")
            return

        response = requests.post(
            f"https://api.powerbi.com/v1.0/myorg/datasets/{dataset['id']}/refreshes",
            headers=headers,
            json={},
            timeout=30,
        )
        if response.status_code == 429:
            retry_after = _rate_limit_cooldown(response, state)
            log(f"Power BI rate limit; tam dung refresh {retry_after} giay")
            return
        if response.status_code == 202:
            state["last_success_ts"] = time.time()
            state["cooldown_until_ts"] = 0
            state["refresh_pending"] = False
            _write_refresh_state(state)
            log("Power BI refresh thanh cong! (202 Accepted)")
        else:
            log(f"Power BI refresh that bai: HTTP {response.status_code} — {response.text[:200]}")
    except Exception as exc:
        log(f"Loi refresh Power BI: {exc}")

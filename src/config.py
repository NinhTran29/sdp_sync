import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

SDP_API_URL = os.getenv("SDP_API_URL")
SDP_API_KEY = os.getenv("SDP_API_KEY")

PBI_TENANT_ID = os.getenv("PBI_TENANT_ID")
PBI_CLIENT_ID = os.getenv("PBI_CLIENT_ID")
PBI_USERNAME = os.getenv("PBI_USERNAME")
PBI_PASSWORD = os.getenv("PBI_PASSWORD")
PBI_DATASET_NAME = os.getenv("PBI_DATASET_NAME")


def _configured_path(name, default):
    path = Path(os.getenv(name, default)).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return str(path)


PBI_REFRESH_STATE_FILE = _configured_path(
    "PBI_REFRESH_STATE_FILE", "data/pbi_refresh_state.json"
)
try:
    PBI_REFRESH_MIN_INTERVAL_SECONDS = max(
        60, int(os.getenv("PBI_REFRESH_MIN_INTERVAL_SECONDS", "900"))
    )
except ValueError:
    PBI_REFRESH_MIN_INTERVAL_SECONDS = 900


OUTPUT = _configured_path("OUTPUT_PATH", "data/raw/sdp_data.csv")
LOG_FILE = _configured_path("LOG_PATH", "data/raw/sdp_sync.log")
TIME_FILE = _configured_path("TIME_FILE", "data/raw/last_sync_time.json")
LOCK_FILE = _configured_path("LOCK_FILE", "data/raw/sdp_sync.lock")
PAGE_SIZE = 100

for runtime_path in (OUTPUT, LOG_FILE, TIME_FILE, LOCK_FILE, PBI_REFRESH_STATE_FILE):
    Path(runtime_path).parent.mkdir(parents=True, exist_ok=True)

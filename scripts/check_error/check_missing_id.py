import requests
import json
import os
from pathlib import Path
from dotenv import load_dotenv

API_URL = "https://sdp.evn.com.vn/api/v3/requests"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
API_KEY = os.getenv("SDP_API_KEY")
if not API_KEY:
    raise RuntimeError("Missing required environment variable: SDP_API_KEY")

# Thu goi truc tiep cac ID bi thieu
missing_ids = [44, 45, 46, 47, 49, 37331, 37397, 38633]

for ticket_id in missing_ids:
    resp = requests.get(
        f"{API_URL}/{ticket_id}",
        headers={"authtoken": API_KEY},
        timeout=30
    )
    if resp.status_code == 200:
        data = resp.json().get("request", {})
        print(f"ID {ticket_id}: status={data.get('status', {}).get('name')} | "
              f"is_trashed={data.get('is_trashed')} | "
              f"group={data.get('group', {}).get('name') if data.get('group') else 'None'}")
    else:
        print(f"ID {ticket_id}: HTTP {resp.status_code} - Khong co quyen truy cap")

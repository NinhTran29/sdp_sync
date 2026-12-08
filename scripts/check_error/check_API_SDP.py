# So sanh so luong ticket tren SDP voi so luong ticket tra ve tu API
import requests
import json
import time
import os
from pathlib import Path
from dotenv import load_dotenv

API_URL = "https://sdp.evn.com.vn/api/v3/requests"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
API_KEY = os.getenv("SDP_API_KEY")
if not API_KEY:
    raise RuntimeError("Missing required environment variable: SDP_API_KEY")

print("Dang dem tong so ticket tren SDP...")
all_sdp_ids = set()
start, page = 1, 1

while True:
    input_data = json.dumps({
        "list_info": {
            "row_count":   100,
            "start_index": start
        }
    })
    try:
        resp = requests.get(
            API_URL,
            headers={"authtoken": API_KEY},
            params={"input_data": input_data},
            timeout=30
        )
        if resp.status_code in [400, 429]:
            print(f"  Rate limit trang {page} - cho 60 giay...")
            time.sleep(60)
            continue
        data = resp.json()
        recs = data.get("requests", [])
        if not recs:
            break
        for r in recs:
            all_sdp_ids.add(str(r.get("id")))
        has_more = data.get("list_info", {}).get("has_more_rows", False)
        if page % 100 == 0:
            print(f"  Trang {page}: tong {len(all_sdp_ids)} IDs")
        if not has_more:
            break
        start += 100
        page  += 1
        time.sleep(1)
    except Exception as e:
        print(f"  Loi: {e}")
        time.sleep(10)

print(f"\nAPI key thay duoc tong: {len(all_sdp_ids)} tickets")
print(f"SDP hien thi:           42031 tickets")
print(f"Chenh lech:             {42031 - len(all_sdp_ids)} tickets")

# Luu danh sach IDs de so sanh
output_path = PROJECT_ROOT / "data" / "raw" / "sdp_all_ids.json"
output_path.parent.mkdir(parents=True, exist_ok=True)
with open(output_path, "w", encoding="utf-8") as f:
    json.dump(list(all_sdp_ids), f)
print("Da luu sdp_all_ids.json")

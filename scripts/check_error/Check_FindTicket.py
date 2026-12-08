# Script này nhằm tìm ticket bị thiếu hoặc thừa trong file CSV so với danh sách ticket trên SDP.
import pandas as pd
import json
import csv
from pathlib import Path

DATA_RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

# Doc danh sach IDs tu SDP (vua lay o buoc truoc)
with open(DATA_RAW / "sdp_all_ids.json") as f:
    sdp_ids = set(json.load(f))

# Doc CSV
df = pd.read_csv(
    DATA_RAW / "sdp_data.csv",
    dtype=str
)
csv_ids = set(df["Request ID"].tolist())

missing = sdp_ids - csv_ids
extra   = csv_ids - sdp_ids

print(f"SDP co:              {len(sdp_ids)} tickets")
print(f"CSV co:              {len(csv_ids)} tickets")
print(f"Thieu trong CSV:     {len(missing)} tickets")
print(f"Thua trong CSV:      {len(extra)} tickets")
print(f"Cac ID bi thieu: {sorted(missing, key=lambda x: int(x) if x.isdigit() else 0)}")

import json
import pandas as pd
from pathlib import Path

DATA_RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

# Doc CSV
df = pd.read_csv(DATA_RAW / "sdp_data.csv", dtype=str)
existing_ids = set(df["Request ID"].dropna().tolist())

# Doc last_sync
with open(DATA_RAW / "last_sync.json") as f:
    sync = json.load(f)
synced_ids = set(sync.keys())

print(f"CSV co:        {len(existing_ids)} tickets")
print(f"last_sync co:  {len(synced_ids)} tickets")
print(f"Co trong CSV nhung khong trong sync: {len(existing_ids - synced_ids)}")
print(f"Co trong sync nhung khong trong CSV: {len(synced_ids - existing_ids)}")

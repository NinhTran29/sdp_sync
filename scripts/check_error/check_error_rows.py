import pandas as pd
from pathlib import Path

DATA_RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

df = pd.read_csv(
    DATA_RAW / "sdp_data.csv",
    dtype=str
)

# Tim cac dong co Request ID khong phai so
mask_id = pd.to_numeric(df["Request ID"], errors="coerce").isna()
print(f"=== Dong co Request ID loi ({mask_id.sum()} dong) ===")
print(df[mask_id][["Request ID", "Subject", "Created Time",
                    "Completed Time", "Last Updated Time"]].to_string())

# Tim cac dong co Completed Time bat thuong
print("\n=== Gia tri Completed Time cua 2 dong loi ===")
print(df[mask_id]["Completed Time"].tolist())
print(df[mask_id]["Last Updated Time"].tolist())
print(df[mask_id]["Created Time"].tolist())
print(df[mask_id]["DueBy Time"].tolist())

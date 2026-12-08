import pandas as pd
import os
from pathlib import Path

DATA_RAW = Path(__file__).resolve().parents[2] / "data" / "raw"
INPUT = DATA_RAW / "sdp_data.csv"

print("Dang doc CSV...")
df = pd.read_csv(INPUT, dtype=str)
print(f"Truoc khi xoa: {len(df.columns)} cot")
print(list(df.columns))

# Xoa tat ca cot cu/thua
old_cols = [
    # Cot he thong cu
    "id", "subject", "short_description", "created_time",
    "status", "priority", "technician", "group", "requester",
    # Cot UDF ten cu khong dau
    "Phan loai",
    "Phan loai chi tiet",
    "Ly do Onhold",
    "Issue trung lap",
    "Trang thai theo 5249",
    "Don vi KH cap 1",
    "Don vi KH cap 2",
    # Cot 100% null
    "Short Description",
]

cols_found   = [c for c in old_cols if c in df.columns]
cols_missing = [c for c in old_cols if c not in df.columns]

print(f"\nCot se bi xoa ({len(cols_found)}): {cols_found}")
print(f"Cot khong tim thay ({len(cols_missing)}): {cols_missing}")

df = df.drop(columns=cols_found)

print(f"\nSau khi xoa: {len(df.columns)} cot")
print(list(df.columns))

# Luu lai
df.to_csv(INPUT, index=False, encoding="utf-8-sig")
print(f"\nDa luu lai CSV: {len(df)} ban ghi x {len(df.columns)} cot")

# Xoa last_sync.json de force re-fetch
state_file = DATA_RAW / "last_sync.json"
if os.path.exists(state_file):
    os.remove(state_file)
    print("Da xoa last_sync.json → Script se re-fetch toan bo lan chay tiep theo")
else:
    print("last_sync.json khong ton tai (da bi xoa truoc do)")

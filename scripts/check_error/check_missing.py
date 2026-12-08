import pandas as pd
from pathlib import Path

DATA_RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

df = pd.read_csv(
    DATA_RAW / "sdp_data.csv",
    dtype=str
)

df["Request ID"] = pd.to_numeric(df["Request ID"], errors="coerce")
df = df.dropna(subset=["Request ID"])
df["Request ID"] = df["Request ID"].astype(int)

id_max = df["Request ID"].max()
id_min = df["Request ID"].min()
print(f"ID lon nhat : {id_max}")
print(f"ID nho nhat : {id_min}")
print(f"Tong ban ghi: {len(df)}")

# Kiem tra khoang trong
all_ids  = set(range(id_min, id_max + 1))
existing = set(df["Request ID"].tolist())
missing  = sorted(all_ids - existing)

print(f"\nSo ID bi trong trong khoang: {len(missing)}")
print(f"10 ID dau tien bi thieu: {missing[:10]}")
print(f"10 ID cuoi cung bi thieu: {missing[-10:]}")

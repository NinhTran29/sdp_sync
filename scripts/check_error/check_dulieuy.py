import pandas as pd
from pathlib import Path

DATA_RAW = Path(__file__).resolve().parents[2] / "data" / "raw"

df = pd.read_csv(
    DATA_RAW / "sdp_data.csv",
    dtype=str
)

# Tim cac dong co Request ID la null/rong
mask = df["Request ID"].isna() | (df["Request ID"].str.strip() == "")
print(f"So dong Request ID null/trong: {mask.sum()}")
print(df[mask].to_string())

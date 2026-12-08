import csv
from datetime import datetime
from pathlib import Path

DATE_COLS = [
    "Created Time",
    "DueBy Time",
    "Resolved Time",
    "Completed Time",
    "Onhold time",
    "Last Updated Time",
]


def parse_sdp_date(display_value):
    if not display_value:
        return None
    value = str(display_value).strip()
    if value in ("None", "nan", ""):
        return None
    formats = (
        "%d/%m/%Y %I:%M %p",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d-%m-%y %H:%M:%S",
        "%d-%m-%y %H:%M",
    )
    for date_format in formats:
        try:
            return datetime.strptime(value, date_format).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return None


def save_to_csv(df, path):
    df = df.copy()
    for column in DATE_COLS:
        if column in df.columns:
            df[column] = df[column].apply(parse_sdp_date)
            df[column] = df[column].fillna("").astype(str)
            df[column] = df[column].replace({"None": "", "nan": ""})
    if "Overdue Status" in df.columns:
        df["Overdue Status"] = df["Overdue Status"].map(
            {
                True: "TRUE",
                False: "FALSE",
                "True": "TRUE",
                "False": "FALSE",
                "TRUE": "TRUE",
                "FALSE": "FALSE",
            }
        ).fillna("FALSE")
    for column in df.columns:
        if column not in DATE_COLS and column != "Overdue Status":
            df[column] = (
                df[column]
                .astype(str)
                .str.replace("\n", " ", regex=False)
                .str.replace("\r", " ", regex=False)
                .str.replace("None", "", regex=False)
                .str.strip()
            )
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(
        output_path,
        index=False,
        encoding="utf-8-sig",
        quoting=csv.QUOTE_NONNUMERIC,
    )

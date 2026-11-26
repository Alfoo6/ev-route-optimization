
from pathlib import Path
import pandas as pd

DATA_PATH = Path(__file__).resolve().parents[1] / "data/raw/chargers_spain.csv"

print("EV ROUTING - DATA INSPECTION")
print("=" * 50)

# Load dataset
df = pd.read_csv(
    DATA_PATH,
    sep=";",
    # The source export is UTF-16 little-endian without a byte-order mark.
    encoding="utf-16-le",
    low_memory=False,
)

# Basic information
print(f"\nTotal rows: {len(df):,}")
print(f"Total columns: {len(df.columns)}")

print("\n========== COLUMNS ==========")
print(df.dtypes.to_string())

print("\n========== SAMPLE ==========")
print(df.head(5).to_string())

print("\n========== MISSING VALUES ==========")
missing = df.isna().sum().sort_values(ascending=False)
print(missing.to_string())

print("\n========== DUPLICATES ==========")
print(f"Duplicate rows: {df.duplicated().sum():,}")

print("\n========== NUMERIC COLUMNS ==========")
print(df.describe().to_string())

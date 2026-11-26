
from charger_data import DATA_PATH, load_chargers

print("EV ROUTING - DATA INSPECTION")
print("=" * 50)

# Load dataset
df = load_chargers(DATA_PATH)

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

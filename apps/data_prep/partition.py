import pandas as pd
from pathlib import Path

# Remove parse_dates — TransactionDT is raw integers, not date strings
df = pd.read_csv("data/raw/train_transaction.csv")

df["event_timestamp"] = pd.to_datetime(df["TransactionDT"], unit="s", origin="2017-11-30", utc=True)
df["event_date"] = df["event_timestamp"].dt.date

output_dir = Path("/mnt/nfs/fraud/transactions")
for date, group in df.groupby("event_date"):
    path = output_dir / f"date={date}"
    path.mkdir(parents=True, exist_ok=True)
    group.drop(columns=["event_date"]).to_parquet(path / "part-0.parquet", index=False, allow_truncated_timestamps=False)

print(f"Partitioned {len(df)} rows into {df['event_date'].nunique()} partitions")
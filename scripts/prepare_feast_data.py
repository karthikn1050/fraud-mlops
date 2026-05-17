"""Convert raw CSVs to Feast-compatible parquets with event_timestamp."""
if __name__ != "__main__":
    raise ImportError("This script is not a module — run it directly.")

import pandas as pd
from pathlib import Path

BASE_DT = pd.Timestamp("2020-09-01")  # IEEE dataset starts around this date

tx = pd.read_csv("data/raw/train_transaction.csv")
tx["event_timestamp"] = BASE_DT + pd.to_timedelta(tx["TransactionDT"], unit="s")
tx["TransactionID"] = tx["TransactionID"].astype(str)

float_cols = tx.select_dtypes("float64").columns
tx[float_cols] = tx[float_cols].astype("float32")

out = Path("feature_store/data")
out.mkdir(exist_ok=True)
tx.to_parquet(out / "transactions.parquet", index=False)
print(f"transactions.parquet: {len(tx):,} rows")

id_df = pd.read_csv("data/raw/train_identity.csv")
id_df["TransactionID"] = id_df["TransactionID"].astype(str)
id_df = id_df.merge(tx[["TransactionID", "event_timestamp"]], on="TransactionID", how="left")
id_df["TransactionID"] = id_df["TransactionID"].astype(str)

float_cols = id_df.select_dtypes("float64").columns
id_df[float_cols] = id_df[float_cols].astype("float32")

id_df.to_parquet(out / "identity.parquet", index=False)
print(f"identity.parquet: {len(id_df):,} rows")

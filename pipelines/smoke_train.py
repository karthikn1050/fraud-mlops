"""Fast smoke train on N rows — used by PR CI to catch obvious regressions."""
import argparse
import sys

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split
import xgboost as xgb

NUM_COLS = [
    "TransactionAmt",
    "card1", "card2", "card3", "card5",
    "addr1", "addr2",
    "dist1",
    "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8",
    "C9", "C10", "C11", "C12", "C13", "C14",
    "D1", "D2", "D3", "D4", "D5", "D10", "D15",
    "V12", "V13", "V14", "V15", "V17", "V20",
]

MIN_AUC = 0.5


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument(
        "--data",
        default="data/raw/train_transaction.csv",
    )
    args = parser.parse_args()

    df = pd.read_csv(args.data, nrows=args.rows)
    present = [c for c in NUM_COLS if c in df.columns]
    X = df[present].fillna(-999).values
    y = df["isFraud"].values

    X_tr, X_val, y_tr, y_val = train_test_split(
        X, y, test_size=0.2, random_state=42, stratify=y
    )

    model = xgb.XGBClassifier(
        n_estimators=50,
        max_depth=4,
        use_label_encoder=False,
        eval_metric="auc",
        verbosity=0,
    )
    model.fit(X_tr, y_tr)

    proba = model.predict_proba(X_val)[:, 1]
    auc = roc_auc_score(y_val, proba)
    print(f"Smoke AUC on {args.rows} rows: {auc:.4f}")

    if auc < MIN_AUC:
        print(f"FAIL: AUC {auc:.4f} < minimum {MIN_AUC}", file=sys.stderr)
        sys.exit(1)

    print("PASS")


if __name__ == "__main__":
    main()

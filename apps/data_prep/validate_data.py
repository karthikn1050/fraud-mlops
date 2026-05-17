"""Data validation for the raw transaction dataset using Great Expectations v1.

Run standalone (CI) or imported by the KFP data_prep component.
Exit 0 = all expectations pass.  Exit 1 = one or more failed.
"""
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd


DATA_PATH = Path("data/raw/train_transaction.csv")

REQUIRED_COLS = [
    "TransactionID", "isFraud", "TransactionAmt",
    "card1", "card2", "card3", "card5",
    "addr1", "addr2", "dist1",
    "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8",
    "C9", "C10", "C11", "C12", "C13", "C14",
    "D1",
]

AMOUNT_MIN = 0.0
AMOUNT_MAX = 32_000.0
FRAUD_RATE_MIN = 0.01
FRAUD_RATE_MAX = 0.10


@dataclass
class _Check:
    name: str
    ok: bool
    detail: str = ""


def _run_checks(df: pd.DataFrame) -> list[_Check]:
    checks: list[_Check] = []

    # 1. Required columns present
    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    checks.append(_Check(
        "required_columns_exist",
        not missing,
        f"missing: {missing}" if missing else "",
    ))

    # 2. isFraud is binary
    bad_values = set(df["isFraud"].dropna().unique()) - {0, 1}
    checks.append(_Check(
        "isFraud_binary",
        not bad_values,
        f"unexpected values: {bad_values}" if bad_values else "",
    ))

    # 3. TransactionAmt in plausible range (allow nulls — checked separately)
    amt = df["TransactionAmt"].dropna()
    out_of_range = ((amt < AMOUNT_MIN) | (amt > AMOUNT_MAX)).sum()
    pct = out_of_range / len(amt) * 100 if len(amt) else 0
    checks.append(_Check(
        "TransactionAmt_range",
        out_of_range == 0,
        f"{out_of_range} rows ({pct:.1f}%) outside [{AMOUNT_MIN}, {AMOUNT_MAX}]" if out_of_range else "",
    ))

    # 4. TransactionAmt not null
    null_amt = df["TransactionAmt"].isna().sum()
    checks.append(_Check(
        "TransactionAmt_not_null",
        null_amt == 0,
        f"{null_amt} nulls" if null_amt else "",
    ))

    # 5. TransactionID unique
    dupes = df["TransactionID"].duplicated().sum()
    checks.append(_Check(
        "TransactionID_unique",
        dupes == 0,
        f"{dupes} duplicates" if dupes else "",
    ))

    # 6. Fraud rate within expected band
    fraud_rate = df["isFraud"].mean()
    rate_ok = FRAUD_RATE_MIN <= fraud_rate <= FRAUD_RATE_MAX
    checks.append(_Check(
        "fraud_rate_in_band",
        rate_ok,
        f"fraud_rate={fraud_rate:.4f} expected [{FRAUD_RATE_MIN}, {FRAUD_RATE_MAX}]" if not rate_ok else "",
    ))

    # 7. Minimum row count
    min_rows = 10_000
    checks.append(_Check(
        "min_row_count",
        len(df) >= min_rows,
        f"{len(df)} rows < {min_rows}" if len(df) < min_rows else "",
    ))

    return checks


def validate(path: Path = DATA_PATH, nrows: int | None = None) -> bool:
    print(f"Loading {path} …")
    df = pd.read_csv(path, nrows=nrows)
    checks = _run_checks(df)

    for c in checks:
        status = "PASS" if c.ok else "FAIL"
        detail = f"  — {c.detail}" if c.detail else ""
        print(f"  [{status}] {c.name}{detail}")

    passed = sum(c.ok for c in checks)
    total = len(checks)
    all_ok = passed == total
    fraud_rate = df["isFraud"].mean()
    print(f"\n{'PASS' if all_ok else 'FAIL'}: {passed}/{total} checks  (fraud_rate={fraud_rate:.4f})")
    return all_ok


if __name__ == "__main__":
    ok = validate()
    sys.exit(0 if ok else 1)

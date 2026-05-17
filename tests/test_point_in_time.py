import pytest
import pandas as pd
from feast import FeatureStore

def test_no_future_leakage():
    store = FeatureStore(repo_path="apps/feature_store")

    entity_df = pd.DataFrame({
        "card1": [1039, 1039],
        "event_timestamp": [
            pd.Timestamp("2017-12-01 14:00:00", tz="UTC"),
            pd.Timestamp("2017-12-01 15:00:00", tz="UTC"),
        ],
    })

    features = store.get_historical_features(
        entity_df=entity_df,
        features=["card_features:TransactionAmt"],
    ).to_df()

    row_10 = features[features["event_timestamp"] == pd.Timestamp("2017-12-01 14:00:00", tz="UTC")]
    row_12 = features[features["event_timestamp"] == pd.Timestamp("2017-12-01 15:00:00", tz="UTC")]

    assert not row_10["TransactionAmt"].equals(row_12["TransactionAmt"]), \
        "Point-in-time join may be leaking future data"

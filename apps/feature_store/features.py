from datetime import timedelta
from feast import Entity, FeatureView, Field, FileSource
from feast.types import Float32
from feast.value_type import ValueType  # ← correct import

card = Entity(name="card_id", join_keys=["card1"], value_type=ValueType.INT64)
merchant = Entity(name="merchant_id", join_keys=["addr1"], value_type=ValueType.STRING)

transaction_source = FileSource(
    path="/mnt/nfs/fraud/transactions/",
    timestamp_field="event_timestamp",
)

card_features = FeatureView(
    name="card_features",
    entities=[card],
    ttl=timedelta(days=30),
    schema=[
        Field(name="TransactionAmt", dtype=Float32),
        Field(name="card2", dtype=Float32),
        Field(name="card3", dtype=Float32),
        Field(name="card5", dtype=Float32),
    ],
    source=transaction_source,
)

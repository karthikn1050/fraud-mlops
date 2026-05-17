from datetime import timedelta
from feast import Entity, FeatureView, Field, FileSource
from feast.types import Float32, Int64, String

transaction = Entity(name="transaction", join_keys=["TransactionID"])

transaction_source = FileSource(
    path="data/transactions.parquet",
    timestamp_field="event_timestamp",
)

identity_source = FileSource(
    path="data/identity.parquet",
    timestamp_field="event_timestamp",
)

transaction_features = FeatureView(
    name="transaction_features",
    entities=[transaction],
    ttl=timedelta(days=365),
    schema=[
        Field(name="TransactionAmt", dtype=Float32),
        Field(name="ProductCD", dtype=String),
        Field(name="card1", dtype=Float32),
        Field(name="card2", dtype=Float32),
        Field(name="card3", dtype=Float32),
        Field(name="card5", dtype=Float32),
        Field(name="addr1", dtype=Float32),
        Field(name="addr2", dtype=Float32),
        Field(name="dist1", dtype=Float32),
        Field(name="P_emaildomain", dtype=String),
        Field(name="R_emaildomain", dtype=String),
        Field(name="C1", dtype=Float32),
        Field(name="C2", dtype=Float32),
        Field(name="C6", dtype=Float32),
        Field(name="C7", dtype=Float32),
        Field(name="C9", dtype=Float32),
        Field(name="C11", dtype=Float32),
        Field(name="C13", dtype=Float32),
        Field(name="C14", dtype=Float32),
        Field(name="D1", dtype=Float32),
        Field(name="D4", dtype=Float32),
        Field(name="D10", dtype=Float32),
        Field(name="D15", dtype=Float32),
        Field(name="M4", dtype=String),
        Field(name="M6", dtype=String),
        Field(name="V12", dtype=Float32),
        Field(name="V13", dtype=Float32),
        Field(name="V14", dtype=Float32),
        Field(name="V17", dtype=Float32),
        Field(name="V20", dtype=Float32),
        Field(name="V29", dtype=Float32),
        Field(name="V30", dtype=Float32),
        Field(name="V33", dtype=Float32),
        Field(name="V34", dtype=Float32),
        Field(name="isFraud", dtype=Int64),
    ],
    source=transaction_source,
)

identity_features = FeatureView(
    name="identity_features",
    entities=[transaction],
    ttl=timedelta(days=365),
    schema=[
        Field(name="id_01", dtype=Float32),
        Field(name="id_02", dtype=Float32),
        Field(name="id_05", dtype=Float32),
        Field(name="id_06", dtype=Float32),
        Field(name="id_11", dtype=Float32),
        Field(name="id_13", dtype=Float32),
        Field(name="id_17", dtype=Float32),
        Field(name="id_19", dtype=Float32),
        Field(name="id_20", dtype=Float32),
        Field(name="id_30", dtype=String),
        Field(name="id_31", dtype=String),
        Field(name="id_33", dtype=String),
        Field(name="DeviceType", dtype=String),
        Field(name="DeviceInfo", dtype=String),
    ],
    source=identity_source,
)

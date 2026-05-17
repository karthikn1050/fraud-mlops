import os, time, random, uuid
from confluent_kafka import SerializingProducer
from confluent_kafka.schema_registry import SchemaRegistryClient
from confluent_kafka.schema_registry.avro import AvroSerializer
from confluent_kafka.serialization import StringSerializer

BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "localhost:9092")
SCHEMA_REGISTRY = os.getenv("SCHEMA_REGISTRY_URL", "http://localhost:8081")
SCHEMA_DIR = os.path.join(os.path.dirname(__file__), "schemas")

with open(os.path.join(SCHEMA_DIR, "transaction.avsc")) as f:
    schema_str = f.read()

sr_client = SchemaRegistryClient({"url": SCHEMA_REGISTRY})
avro_serializer = AvroSerializer(sr_client, schema_str)

producer = SerializingProducer(
    {
        "bootstrap.servers": BOOTSTRAP,
        "key.serializer": StringSerializer("utf_8"),
        "value.serializer": avro_serializer,
    }
)

print(f"Producing to {BOOTSTRAP} via schema registry {SCHEMA_REGISTRY}")

while True:
    record = {
        "transaction_id": str(uuid.uuid4()),
        "card_id": f"card_{random.randint(1, 1000)}",
        "amount": round(random.uniform(1, 5000), 2),
        "merchant_id": f"merchant_{random.randint(1, 500)}",
        "event_time": int(time.time() * 1000),
    }
    producer.produce(topic="transactions", key=record["transaction_id"], value=record)
    producer.poll(0)
    print(f"Produced: {record['transaction_id']} amt={record['amount']}")
    time.sleep(0.1)

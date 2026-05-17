"""
Card velocity (5-minute tumbling window) computed from the transactions Kafka topic.

Local dev: runs as a plain Python process using confluent-kafka + threading.
Production: submit as a PyFlink job to the Flink Kubernetes operator.
"""
import os, io, struct, json, time, threading, collections, requests
import fastavro
import redis as redislib
from confluent_kafka import Consumer, KafkaError

KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "localhost:9092")
SCHEMA_REGISTRY = os.getenv("SCHEMA_REGISTRY_URL", "http://localhost:8081")
REDIS_HOST      = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT      = int(os.getenv("REDIS_PORT", "6379"))
WINDOW_SECONDS  = 5 * 60

_schema_cache = {}

def fetch_schema(schema_id: int) -> dict:
    if schema_id not in _schema_cache:
        url = f"{SCHEMA_REGISTRY}/schemas/ids/{schema_id}"
        _schema_cache[schema_id] = json.loads(requests.get(url).json()["schema"])
    return _schema_cache[schema_id]

def decode_avro(raw: bytes) -> dict:
    assert raw[0] == 0, "not a confluent avro message"
    schema_id = struct.unpack(">I", raw[1:5])[0]
    parsed = fastavro.parse_schema(fetch_schema(schema_id))
    return fastavro.schemaless_reader(io.BytesIO(raw[5:]), parsed)


class VelocityWindow:
    """Tumbling window that counts transactions per card_id and flushes to Redis."""

    def __init__(self):
        self._lock    = threading.Lock()
        self._counts  = collections.defaultdict(int)
        self._redis   = redislib.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)
        self._thread  = threading.Thread(target=self._flush_loop, daemon=True)
        self._thread.start()

    def record(self, card_id: str):
        with self._lock:
            self._counts[card_id] += 1

    def _flush_loop(self):
        while True:
            time.sleep(WINDOW_SECONDS)
            with self._lock:
                counts, self._counts = self._counts, collections.defaultdict(int)
            if counts:
                pipe = self._redis.pipeline()
                for card_id, count in counts.items():
                    key = f"velocity:5m:{card_id}"
                    pipe.setex(key, WINDOW_SECONDS * 2, count)
                pipe.execute()
                print(f"[flush] wrote {len(counts)} card velocities to Redis", flush=True)


def main():
    window = VelocityWindow()

    consumer = Consumer({
        "bootstrap.servers": KAFKA_BOOTSTRAP,
        "group.id":          "flink-velocity",
        "auto.offset.reset": "latest",
    })
    consumer.subscribe(["transactions"])

    print(f"Consuming from {KAFKA_BOOTSTRAP} → topic=transactions", flush=True)
    try:
        while True:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                if msg.error().code() != KafkaError._PARTITION_EOF:
                    print(f"[error] {msg.error()}", flush=True)
                continue
            try:
                record = decode_avro(msg.value())
                window.record(record["card_id"])
                print(f"[recv] card={record['card_id']} amt={record['amount']}", flush=True)
            except Exception as e:
                print(f"[warn] decode error: {e}", flush=True)
    finally:
        consumer.close()


if __name__ == "__main__":
    main()

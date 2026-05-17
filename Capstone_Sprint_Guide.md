# Capstone Sprint Guide — What to Do & How to Do It

> Fraud Detection MLOps Platform on bare metal K8s.  
> This file is the execution manual. Follow sprints in order. Each step has the exact command or config you need, plus a plain-English description of what each script does.

---

## Sprint 0 — Repo + Cluster Hygiene

**Goal:** Empty cluster → structured repo, ArgoCD, Vault, Kyverno policies.

---

### Step 0.1 — Create Mono-Repo Structure

*Creates the top-level folder skeleton so every component has a predictable home from day one.*

```bash
mkdir -p fraud-mlops/{apps,pipelines,infra/{argocd,vault,kyverno},notebooks,companion-distributed-training,companion-edge}
cd fraud-mlops
git init
```

Directory purpose:
- `apps/` — application source code (feature pipeline, serving, co-pilot)
- `pipelines/` — Kubeflow Pipeline definitions, Airflow DAGs
- `infra/` — all Kubernetes manifests, Helm values, ArgoCD apps
- `notebooks/` — EDA, threshold-setting, benchmarks
- `companion-distributed-training/` — DDP fine-tuning project
- `companion-edge/` — Greengrass component + ONNX export

---

### Step 0.2 — Bootstrap ArgoCD App-of-Apps

**What:** ArgoCD watches `infra/argocd/` and auto-deploys everything on git push.

*This YAML is the "root" ArgoCD application. Once applied, every other YAML you drop into `infra/argocd/` is automatically deployed to the cluster on merge — you never `kubectl apply` anything manually again.*

```yaml
# infra/argocd/app-of-apps.yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: app-of-apps
  namespace: argocd
spec:
  project: default
  source:
    repoURL: https://github.com/karthikn1050/fraud-mlops
    targetRevision: main
    path: infra/argocd
  destination:
    server: https://kubernetes.default.svc
    namespace: argocd
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
```

Apply it once manually:
```bash
kubectl apply -f infra/argocd/app-of-apps.yaml
```

After this, every file you add under `infra/argocd/` is auto-deployed on merge to main.

---

### Step 0.3 — Deploy Vault

**What:** HashiCorp Vault stores all secrets. No secrets in env vars or K8s Secrets (plain-text).

*Installs Vault on the cluster and wires it to Kubernetes auth so pods can authenticate with their ServiceAccount token and pull secrets at startup via a sidecar — no hardcoded passwords anywhere in the repo.*

```bash
helm repo add hashicorp https://helm.releases.hashicorp.com
helm install vault hashicorp/vault -n vault --create-namespace \
  --set "server.ha.enabled=false" \
  --set "server.dataStorage.storageClass=nfs-client"
```

Init and unseal:
```bash
kubectl exec -n vault vault-0 -- vault operator init -key-shares=3 -key-threshold=2
# Save the unseal keys and root token somewhere safe (password manager)
kubectl exec -n vault vault-0 -- vault operator unseal <key1>
kubectl exec -n vault vault-0 -- vault operator unseal <key2>
```

Enable Kubernetes auth so pods can get secrets:
```bash
kubectl exec -n vault vault-0 -- vault auth enable kubernetes
kubectl exec -n vault vault-0 -- vault write auth/kubernetes/config \
  kubernetes_host="https://$(kubectl get svc kubernetes -o jsonpath='{.spec.clusterIP}'):443"
```

*These pod annotations tell the Vault Agent sidecar which secret to fetch and how to render it as an env-var shell file that the main container sources on startup — zero secrets touch the filesystem or env at deploy time.*

```yaml
# Add these annotations to any pod that needs secrets
annotations:
  vault.hashicorp.com/agent-inject: "true"
  vault.hashicorp.com/role: "fraud-app"
  vault.hashicorp.com/agent-inject-secret-db: "secret/data/fraud/db"
  vault.hashicorp.com/agent-inject-template-db: |
    {{- with secret "secret/data/fraud/db" -}}
    export DB_PASSWORD="{{ .Data.data.password }}"
    {{- end }}
```

---

### Step 0.4 — Deploy Kyverno + Policies

**What:** Kyverno is an admission controller that enforces policies before pods start.

*Installs Kyverno as a validating webhook — Kubernetes calls it before scheduling any pod, and Kyverno accepts or rejects based on the policies below.*

```bash
helm repo add kyverno https://kyverno.github.io/kyverno/
helm install kyverno kyverno/kyverno -n kyverno --create-namespace
```

**Policy 1 — require-resource-limits:** *Blocks any pod that doesn't declare CPU and memory limits. Prevents a runaway process from starving other pods on the node.*

```yaml
# infra/kyverno/require-resource-limits.yaml
apiVersion: kyverno.io/v1
kind: ClusterPolicy
metadata:
  name: require-resource-limits
spec:
  validationFailureAction: Enforce
  rules:
  - name: check-container-resources
    match:
      resources:
        kinds: [Pod]
    validate:
      message: "CPU and memory limits are required."
      pattern:
        spec:
          containers:
          - resources:
              limits:
                cpu: "?*"
                memory: "?*"
```

**Policy 2 — disallow-latest-tag:** *Rejects pods using `:latest` image tags. Forces explicit versioning so deployments are reproducible and rollback works.*

```yaml
# infra/kyverno/disallow-latest-tag.yaml
apiVersion: kyverno.io/v1
kind: ClusterPolicy
metadata:
  name: disallow-latest-tag
spec:
  validationFailureAction: Enforce
  rules:
  - name: require-image-tag
    match:
      resources:
        kinds: [Pod]
    validate:
      message: "Image tag ':latest' is not allowed."
      pattern:
        spec:
          containers:
          - image: "!*:latest"
```

**Policy 3 — require-non-root:** *Blocks pods that run as root (UID 0). Limits blast radius if a container is compromised.*

```yaml
# infra/kyverno/require-non-root.yaml
apiVersion: kyverno.io/v1
kind: ClusterPolicy
metadata:
  name: require-non-root
spec:
  validationFailureAction: Enforce
  rules:
  - name: check-non-root
    match:
      resources:
        kinds: [Pod]
    validate:
      message: "Containers must not run as root."
      pattern:
        spec:
          containers:
          - securityContext:
              runAsNonRoot: true
```

**Policy 4 — verify-image-signature (add after Sprint 4):** *Checks that every image in the `fraud-serving` namespace has a valid Cosign signature before the pod starts. If someone pushes an unsigned or tampered image, Kyverno rejects it at admission.*

```yaml
# infra/kyverno/verify-image-signature.yaml
apiVersion: kyverno.io/v1
kind: ClusterPolicy
metadata:
  name: verify-image-signature
spec:
  validationFailureAction: Enforce
  rules:
  - name: verify-cosign
    match:
      resources:
        kinds: [Pod]
        namespaces: [fraud-serving]
    verifyImages:
    - image: "harbor.local/fraud/*"
      attestors:
      - entries:
        - keys:
            publicKeys: |-
              -----BEGIN PUBLIC KEY-----
              <your cosign public key>
              -----END PUBLIC KEY-----
```

Apply all policies:
```bash
kubectl apply -f infra/kyverno/
```

---

## Sprint 1 — Data + Feast + Streaming

**Goal:** Raw CSV → Parquet on NFS → Feast feature store → Kafka + Flink streaming features → verified no-leakage training set.

---

### Step 1.1 — Download Dataset and Partition

**What:** Use IEEE-CIS Fraud Detection dataset (or PaySim). Partition by event date so point-in-time joins work correctly.

```bash
kaggle competitions download -c ieee-fraud-detection -p data/raw/
unzip data/raw/ieee-fraud-detection.zip -d data/raw/
```

*Reads the raw CSV, converts the integer `TransactionDT` column to a real calendar date, then writes one Parquet file per date into NFS. The `date=YYYY-MM-DD` folder structure is what Feast's `FileSource` reads for point-in-time joins — without it, Feast can't tell which feature values existed at which time.*

```python
# apps/data_prep/partition.py
import pandas as pd
from pathlib import Path

df = pd.read_csv("data/raw/train_transaction.csv", parse_dates=["TransactionDT"])
df["event_date"] = pd.to_datetime(df["TransactionDT"], unit="s", origin="2017-11-30").dt.date

output_dir = Path("/mnt/nfs/fraud/transactions")
for date, group in df.groupby("event_date"):
    path = output_dir / f"date={date}"
    path.mkdir(parents=True, exist_ok=True)
    group.drop(columns=["event_date"]).to_parquet(path / "part-0.parquet", index=False)

print(f"Partitioned {len(df)} rows into {df['event_date'].nunique()} partitions")
```

---

### Step 1.2 — DVC Setup

**What:** DVC versions the data so every training run references an exact data snapshot.

*`dvc add` replaces the raw CSV with a small `.dvc` pointer file that git tracks. The actual file lives in the NFS remote. Any future training run that checks out a specific git commit gets the exact dataset version that was used — full reproducibility.*

```bash
pip install dvc[ssh]
cd fraud-mlops
dvc init
dvc remote add -d nfs-remote /mnt/nfs/dvc-store
dvc add data/raw/train_transaction.csv
git add data/raw/train_transaction.csv.dvc .dvcignore
git commit -m "track raw dataset with DVC"
dvc push
```

---

### Step 1.3 — Feast Feature Store

**What:** Feast defines features once and serves them both offline (training) and online (serving from Redis).

*`feature_store.yaml` tells Feast where to find the offline data (Parquet on NFS), where to write online features (Redis), and where to store its registry (a SQLite-style file on NFS). This single config is what `feast apply` and `feast materialize` both read.*

```python
# apps/feature_store/feature_store.yaml
project: fraud
registry: /mnt/nfs/feast/registry.db
provider: local
online_store:
  type: redis
  connection_string: "redis.feast.svc.cluster.local:6379"
offline_store:
  type: file
```

*`features.py` declares which columns are features, which column is the event timestamp, and which column is the join key. Feast uses this schema to execute point-in-time joins at training time and to know which Redis keys to write at materialization time.*

```python
# apps/feature_store/features.py
from datetime import timedelta
from feast import Entity, FeatureView, Field, FileSource
from feast.types import Float32, Int64

card = Entity(name="card_id", join_keys=["card1"])
merchant = Entity(name="merchant_id", join_keys=["addr1"])

transaction_source = FileSource(
    path="/mnt/nfs/fraud/transactions/",
    event_timestamp_column="TransactionDT",
    timestamp_field="TransactionDT",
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
```

*`feast apply` registers the schema in the registry. `feast materialize-incremental` reads the Parquet files and writes the latest feature values per entity into Redis so the serving path can do sub-millisecond lookups.*

```bash
cd apps/feature_store
feast apply
feast materialize-incremental $(date -u +"%Y-%m-%dT%H:%M:%S")
```

---

### Step 1.4 — Kafka + Schema Registry

**What:** Transactions stream in as Avro events. Schema Registry enforces backward compatibility — you can add fields but not remove them.

```bash
helm repo add bitnami https://charts.bitnami.com/bitnami
helm install kafka bitnami/kafka -n streaming --create-namespace \
  --set kraft.enabled=true \
  --set zookeeper.enabled=false

helm install schema-registry bitnami/schema-registry -n streaming \
  --set kafka.bootstrapServers="kafka.streaming.svc.cluster.local:9092"
```

*This Avro schema is the contract for every transaction event on the Kafka topic. The Schema Registry stores it and rejects any producer that tries to publish a message that breaks backward compatibility — e.g. removing a field that a downstream consumer still reads.*

```json
// apps/streaming/schemas/transaction.avsc
{
  "type": "record",
  "name": "Transaction",
  "namespace": "com.fraud",
  "fields": [
    {"name": "transaction_id", "type": "string"},
    {"name": "card_id",        "type": "string"},
    {"name": "amount",         "type": "double"},
    {"name": "merchant_id",   "type": "string"},
    {"name": "event_time",    "type": "long", "logicalType": "timestamp-millis"}
  ]
}
```

```bash
curl -X POST http://schema-registry.streaming.svc.cluster.local:8081/subjects/transactions-value/versions \
  -H "Content-Type: application/vnd.schemaregistry.v1+json" \
  -d "{\"schema\": $(cat apps/streaming/schemas/transaction.avsc | jq -Rs .)}"
```

*Simulates a live payment system by publishing randomly generated transaction events to Kafka every 100ms. Used during local development and chaos drills — you don't need a real payment processor to test the streaming pipeline.*

```python
# apps/streaming/producer.py
from confluent_kafka import avro
from confluent_kafka.avro import AvroProducer
import time, random, uuid

producer = AvroProducer(
    {
        "bootstrap.servers": "kafka.streaming.svc.cluster.local:9092",
        "schema.registry.url": "http://schema-registry.streaming.svc.cluster.local:8081",
    },
    default_value_schema=avro.load("schemas/transaction.avsc"),
)

while True:
    producer.produce(
        topic="transactions",
        value={
            "transaction_id": str(uuid.uuid4()),
            "card_id": f"card_{random.randint(1, 1000)}",
            "amount": round(random.uniform(1, 5000), 2),
            "merchant_id": f"merchant_{random.randint(1, 500)}",
            "event_time": int(time.time() * 1000),
        },
    )
    time.sleep(0.1)
```

---

### Step 1.5 — Flink Streaming Feature: card_velocity_5m

**What:** Count transactions per card in a 5-minute tumbling window. "Exactly-once" means each event is counted exactly once even if the job restarts.

```bash
helm repo add flink-operator https://downloads.apache.org/flink/flink-kubernetes-operator-1.8.0/
helm install flink-operator flink-operator/flink-kubernetes-operator -n flink --create-namespace
```

*Reads the Kafka transaction stream, groups events by `card_id`, and counts how many transactions that card made in each 5-minute window. The window uses event-time (the timestamp in the message) not wall-clock time, so late-arriving messages land in the correct window. Checkpointing every 60 seconds means if the job crashes and restarts, it replays from the last checkpoint and each event is still counted exactly once. The final count is pushed transactionally to Feast's Redis online store.*

```python
# apps/streaming/flink_velocity.py
from pyflink.datastream import StreamExecutionEnvironment
from pyflink.datastream.connectors.kafka import KafkaSource, KafkaOffsetsInitializer
from pyflink.common import WatermarkStrategy, Duration, Types
from pyflink.datastream.window import TumblingEventTimeWindows
from pyflink.common.time import Time

env = StreamExecutionEnvironment.get_execution_environment()
env.set_parallelism(2)
env.enable_checkpointing(60_000)  # checkpoint every 60s for exactly-once

source = (
    KafkaSource.builder()
    .set_bootstrap_servers("kafka.streaming.svc.cluster.local:9092")
    .set_topics("transactions")
    .set_group_id("flink-velocity")
    .set_starting_offsets(KafkaOffsetsInitializer.latest())
    .build()
)

watermark_strategy = (
    WatermarkStrategy.for_bounded_out_of_orderness(Duration.of_minutes(1))
    .with_idleness(Duration.of_minutes(5))  # handle idle partitions
)

stream = env.from_source(source, watermark_strategy, "Kafka Source")

velocity = (
    stream
    .key_by(lambda x: x["card_id"])
    .window(TumblingEventTimeWindows.of(Time.minutes(5)))
    .reduce(lambda a, b: {**a, "count": a.get("count", 1) + 1})
)

# Push to Feast online store (Redis) via transactional write
velocity.add_sink(FeastRedisSink())  # implement FeastRedisSink using redis-py

env.execute("card_velocity_5m")
```

*Events arriving more than 10 minutes late are routed to a side output instead of being silently dropped. This lets you inspect or reprocess them separately rather than losing them.*

```python
late_output_tag = OutputTag("late-events", Types.MAP(Types.STRING(), Types.FLOAT()))
# In your window operator, set .allowed_lateness(Time.minutes(10))
# and .side_output_late_data(late_output_tag)
```

---

### Step 1.6 — Point-in-Time Correctness Unit Test

**What:** Prove no future data leaks into training features. This is a common interview question — you should have a test that catches it.

*Fetches features for the same card at 10:00 and 12:00, then asserts the two rows are different. If they were identical it would mean Feast joined future data into the earlier timestamp — the classic training-serving skew bug that causes models to look better in training than in production.*

```python
# tests/test_point_in_time.py
import pytest
import pandas as pd
from feast import FeatureStore

def test_no_future_leakage():
    store = FeatureStore(repo_path="apps/feature_store")

    entity_df = pd.DataFrame({
        "card_id": ["card_1", "card_1"],
        "event_timestamp": [
            pd.Timestamp("2017-12-01 10:00:00"),
            pd.Timestamp("2017-12-01 12:00:00"),
        ],
    })

    features = store.get_historical_features(
        entity_df=entity_df,
        features=["card_features:TransactionAmt"],
    ).to_df()

    row_10 = features[features["event_timestamp"] == pd.Timestamp("2017-12-01 10:00:00")]
    row_12 = features[features["event_timestamp"] == pd.Timestamp("2017-12-01 12:00:00")]

    assert not row_10["TransactionAmt"].equals(row_12["TransactionAmt"]), \
        "Point-in-time join may be leaking future data"
```

```bash
pytest tests/test_point_in_time.py -v
```

---

## Sprint 2 — Training + MLflow + Registry

**Goal:** KFP pipeline trains XGBoost, tracks to MLflow, registers model with full lineage.

---

### Step 2.1 — Deploy MLflow

*Installs MLflow backed by Postgres (stores run metadata) and MinIO (stores model artifacts, plots, etc). MinIO is S3-compatible so the same boto3 code works whether you later switch to real AWS S3.*

```bash
helm repo add community-charts https://community-charts.github.io/helm-charts
helm install mlflow community-charts/mlflow -n mlflow --create-namespace \
  --set backendStore.postgres.enabled=true \
  --set backendStore.postgres.host="postgres.mlflow.svc.cluster.local" \
  --set artifactRoot.s3.enabled=true \
  --set artifactRoot.s3.bucket="mlflow-artifacts" \
  --set artifactRoot.s3.awsAccessKeyId="<minio-key>" \
  --set artifactRoot.s3.awsSecretAccessKey="<minio-secret>" \
  --set artifactRoot.s3.s3EndpointUrl="http://minio.minio.svc.cluster.local:9000"

helm install minio bitnami/minio -n minio --create-namespace \
  --set auth.rootUser=admin \
  --set auth.rootPassword=<password> \
  --set defaultBuckets="mlflow-artifacts"
```

---

### Step 2.2 — Kubeflow Pipelines v2 — Training Graph

```bash
pip install kfp==2.7.0
```

*The full KFP v2 pipeline definition. Each `@component` decorator packages the function into its own Docker container so steps run in isolation and can be retried independently. The pipeline wires them together: data_prep writes a Parquet → train reads it → register checks AUC and writes to MLflow Registry.*

- **`data_prep` component** — pulls historical features from Feast for all labeled transactions and writes them as a Parquet file.
- **`train` component** — loads the Parquet, splits train/val, trains XGBoost with early stopping, logs params/metrics/model to MLflow tagged with the exact dataset hash and git SHA so the run is fully reproducible.
- **`register` component** — blocks promotion if AUC < 0.85, then registers the model version in MLflow Registry with provenance tags.

```python
# pipelines/training_pipeline.py
import kfp
from kfp import dsl
from kfp.dsl import component, Output, Input, Dataset, Model, Metrics

@component(base_image="python:3.11", packages_to_install=["pandas","feast","scikit-learn"])
def data_prep(output_dataset: Output[Dataset]):
    from feast import FeatureStore
    import pandas as pd

    store = FeatureStore(repo_path="/app/feature_store")
    # ... fetch historical features
    df.to_parquet(output_dataset.path)

@component(base_image="python:3.11", packages_to_install=["xgboost","mlflow","scikit-learn"])
def train(
    input_dataset: Input[Dataset],
    model_output: Output[Model],
    metrics_output: Output[Metrics],
    dataset_hash: str,
    git_sha: str,
):
    import xgboost as xgb
    import mlflow
    import pandas as pd
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import roc_auc_score

    mlflow.set_tracking_uri("http://mlflow.mlflow.svc.cluster.local:5000")
    mlflow.set_experiment("fraud-detection")

    df = pd.read_parquet(input_dataset.path)
    X = df.drop(columns=["isFraud"])
    y = df["isFraud"]
    X_train, X_val, y_train, y_val = train_test_split(X, y, test_size=0.2, stratify=y)

    with mlflow.start_run() as run:
        mlflow.set_tags({"dataset_hash": dataset_hash, "git_sha": git_sha})
        model = xgb.XGBClassifier(n_estimators=300, max_depth=6, use_label_encoder=False)
        model.fit(X_train, y_train, eval_set=[(X_val, y_val)], early_stopping_rounds=20)

        auc = roc_auc_score(y_val, model.predict_proba(X_val)[:, 1])
        mlflow.log_metric("val_roc_auc", auc)
        mlflow.xgboost.log_model(model, "model")
        metrics_output.log_metric("val_roc_auc", auc)

    model.save_model(model_output.path)

@component(base_image="python:3.11", packages_to_install=["mlflow","xgboost"])
def register(
    model_input: Input[Model],
    metrics_input: Input[Metrics],
    dataset_hash: str,
    git_sha: str,
):
    import mlflow

    mlflow.set_tracking_uri("http://mlflow.mlflow.svc.cluster.local:5000")
    auc = metrics_input.metadata["val_roc_auc"]

    if auc < 0.85:
        raise ValueError(f"Model AUC {auc:.4f} below minimum threshold 0.85")

    result = mlflow.register_model(
        model_uri=f"runs:/{mlflow.active_run().info.run_id}/model",
        name="fraud-xgboost",
        tags={"dataset_hash": dataset_hash, "git_sha": git_sha},
    )
    print(f"Registered version: {result.version}")

@dsl.pipeline(name="fraud-training-pipeline")
def training_pipeline(dataset_hash: str, git_sha: str):
    prep = data_prep()
    trained = train(
        input_dataset=prep.outputs["output_dataset"],
        dataset_hash=dataset_hash,
        git_sha=git_sha,
    )
    register(
        model_input=trained.outputs["model_output"],
        metrics_input=trained.outputs["metrics_output"],
        dataset_hash=dataset_hash,
        git_sha=git_sha,
    )

kfp.compiler.Compiler().compile(training_pipeline, "pipelines/training_pipeline.yaml")
```

```bash
kfp run create \
  --experiment-name fraud-training \
  --pipeline-package-path pipelines/training_pipeline.yaml \
  --argument dataset_hash=$(md5sum data/raw/train_transaction.csv | cut -d' ' -f1) \
  --argument git_sha=$(git rev-parse HEAD)
```

---

### Step 2.3 — Auto-Generate Model Card

*KFP component that runs after training and writes a `model_card.md` as a pipeline artifact. It documents the features used, fairness metrics by transaction-amount bucket, intended use, and known limitations. Because it's a pipeline step, it's always in sync with the model that was just trained — not hand-written and forgotten.*

```python
@component(base_image="python:3.11", packages_to_install=["shap","xgboost","jinja2"])
def generate_model_card(model_input: Input[Model], card_output: Output[Dataset]):
    content = f"""
# Model Card — Fraud Detection XGBoost

## Model Details
- Type: XGBoost Classifier
- Features: card_id, merchant_id, TransactionAmt, card_velocity_5m
- Training data hash: {dataset_hash}
- Code SHA: {git_sha}

## Intended Use
Flag transactions for human review. Not for automated blocking without human approval.

## Known Limitations
- Trained on IEEE-CIS data (2017); distribution shift expected for newer merchant categories.

## Fairness
| Amount Bucket | Precision | Recall |
|---|---|---|
| <$100        | TBD       | TBD    |
| $100–$1000   | TBD       | TBD    |
| >$1000       | TBD       | TBD    |
"""
    with open(card_output.path, "w") as f:
        f.write(content)
```

---

### Step 2.4 — OpenLineage for Lineage Tracking

**What:** Every pipeline step emits lineage events so you can trace: which data → which model → which prediction.

*Installs Marquez, the open-source lineage backend. Airflow and KFP both emit OpenLineage events to it. In the Marquez UI you can click any model version and see exactly which dataset version trained it, or click a dataset and see every model trained from it.*

```bash
helm install marquez marquezproject/marquez -n lineage --create-namespace
```

*In Airflow, setting this env var is all you need — the OpenLineage provider emits dataset-in / dataset-out events automatically for every task.*

```python
# airflow/dags/common.py
from openlineage.airflow import OpenLineageListener
# Airflow picks this up via the listener API automatically if you set:
# AIRFLOW__OPENLINEAGE__TRANSPORT='{"type": "http", "url": "http://marquez.lineage.svc.cluster.local:5000"}'
```

*In KFP, emit manually at the end of each component to record which input dataset was consumed and which output model was produced for this run.*

```python
from openlineage.client import OpenLineageClient
from openlineage.client.run import RunEvent, RunState, Run, Job

client = OpenLineageClient.from_environment()
client.emit(RunEvent(
    eventType=RunState.COMPLETE,
    run=Run(runId=run_id),
    job=Job(namespace="fraud-kfp", name="train"),
    inputs=[DatasetEvent(namespace="fraud", name="train_transactions")],
    outputs=[DatasetEvent(namespace="fraud", name="fraud-xgboost/v1")],
))
```

---

## Sprint 3 — Serving on KServe + Triton

**Goal:** XGBoost model live on GPU via Triton FIL; benchmarked; load-tested.

---

### Step 3.1 — Install KServe

*Installs the KServe CRDs and the built-in serving runtimes (Triton, SKLearn, XGBoost, etc). KServe gives you scale-to-zero, canary routing, and a standard InferenceService API on top of raw Kubernetes deployments.*

```bash
kubectl apply -f https://github.com/kserve/kserve/releases/download/v0.13.0/kserve.yaml
kubectl apply -f https://github.com/kserve/kserve/releases/download/v0.13.0/kserve-runtimes.yaml
```

---

### Step 3.2 — Convert XGBoost to Triton FIL Format

*Saves the trained XGBoost model into the `model_repo/fraud-xgb/1/` path. The `1/` subdirectory is Triton's versioning convention — version 1 is what Triton loads by default.*

```python
# apps/serving/export_model.py
import xgboost as xgb
import os

model = xgb.XGBClassifier()
model.load_model("model.json")

os.makedirs("model_repo/fraud-xgb/1", exist_ok=True)
model.save_model("model_repo/fraud-xgb/1/xgboost.model")
```

*`config.pbtxt` tells Triton everything about how to serve the model: FIL backend (Forest Inference Library — optimized for tree models), input shape of 28 features, output is a single probability, dynamic batching enabled with a 5ms queue delay so Triton accumulates concurrent requests into batches before running inference — maximizes GPU throughput.*

```
# model_repo/fraud-xgb/config.pbtxt
name: "fraud-xgb"
backend: "fil"
max_batch_size: 64
input [{ name: "input__0", data_type: TYPE_FP32, dims: [28] }]
output [{ name: "output__0", data_type: TYPE_FP32, dims: [1] }]
instance_group [{ kind: KIND_GPU, count: 1 }]
parameters [
  { key: "model_type",        value: { string_value: "xgboost" } },
  { key: "predict_proba",     value: { string_value: "true" } },
  { key: "output_class",      value: { string_value: "true" } },
  { key: "threshold",         value: { string_value: "0.5" } }
]
dynamic_batching {
  max_queue_delay_microseconds: 5000
}
```

---

### Step 3.3 — Deploy InferenceService on GPU Node

*GPU variant — the `nodeSelector` and `toleration` pin this pod to your GPU node. The `nvidia.com/gpu: "1"` limit requests one GPU from the device plugin.*

```yaml
# infra/argocd/fraud-serving/inference-service.yaml
apiVersion: serving.kserve.io/v1beta1
kind: InferenceService
metadata:
  name: fraud-xgb-gpu
  namespace: fraud-serving
spec:
  predictor:
    triton:
      storageUri: "nfs:///mnt/nfs/model_repo"
      runtimeVersion: "23.12-py3"
      resources:
        limits:
          nvidia.com/gpu: "1"
          cpu: "4"
          memory: "8Gi"
      nodeSelector:
        gpu: "true"
      tolerations:
      - key: "gpu"
        operator: "Exists"
        effect: "NoSchedule"
```

*CPU variant — same model, no GPU resource request. Deploy both and benchmark them to get the honest CPU vs GPU comparison for tabular XGBoost (CPU often wins on $/inference for tree models).*

```yaml
apiVersion: serving.kserve.io/v1beta1
kind: InferenceService
metadata:
  name: fraud-xgb-cpu
  namespace: fraud-serving
spec:
  predictor:
    triton:
      storageUri: "nfs:///mnt/nfs/model_repo"
      runtimeVersion: "23.12-py3"
      resources:
        limits:
          cpu: "4"
          memory: "8Gi"
```

---

### Step 3.4 — Load Test with k6

*k6 load test that ramps from 200 to 1000 virtual users over 9 minutes, sends real inference requests (28-feature FP32 input in the Triton V2 protocol format), and asserts p95 latency stays under 100ms. The test fails if the SLO is breached. Commit the output file to the repo as evidence.*

```javascript
// reports/loadtest.js
import http from "k6/http";
import { check } from "k6";

export let options = {
  stages: [
    { duration: "2m", target: 200 },
    { duration: "5m", target: 1000 },
    { duration: "2m", target: 0 },
  ],
  thresholds: {
    http_req_duration: ["p(95)<100"],  // p95 < 100ms SLO
  },
};

const payload = JSON.stringify({
  inputs: [{
    name: "input__0",
    shape: [1, 28],
    datatype: "FP32",
    data: Array(28).fill(0.0),
  }],
});

export default function () {
  let res = http.post(
    "http://<LoadBalancer-IP>/v2/models/fraud-xgb/infer",
    payload,
    { headers: { "Content-Type": "application/json" } }
  );
  check(res, { "status 200": (r) => r.status === 200 });
}
```

```bash
k6 run --out json=reports/loadtest-$(date +%Y-%m-%d).json reports/loadtest.js
k6 run reports/loadtest.js > reports/loadtest-$(date +%Y-%m-%d).txt
git add reports/loadtest-*.txt
git commit -m "add load test report $(date +%Y-%m-%d)"
```

**Record numbers to memorize:** p50, p95, p99 for both CPU and GPU variants.

---

### Step 3.5 — Real Prediction Health Endpoint

*FastAPI `/healthz` that makes an actual inference call to Triton with a dummy 28-zero input. Returns HTTP 200 only if Triton responds with a valid prediction. This is stronger than a ping — it catches model loading failures, GPU OOM, and Triton backend crashes that a dummy health check would miss.*

```python
# apps/serving/health.py
from fastapi import FastAPI
import httpx

app = FastAPI()

@app.get("/healthz")
async def health():
    payload = {
        "inputs": [{"name": "input__0", "shape": [1, 28],
                    "datatype": "FP32", "data": [0.0]*28}]
    }
    r = httpx.post("http://localhost:8000/v2/models/fraud-xgb/infer", json=payload)
    r.raise_for_status()
    return {"status": "ok", "prediction": r.json()["outputs"][0]["data"][0]}
```

---

## Sprint 4 — CI/CD + GitOps + Supply Chain

**Goal:** Every PR triggers automated checks; every merge triggers signed, scanned image build and ArgoCD sync.

---

### Step 4.1 — GitHub Actions — PR Pipeline

*Three chained jobs that run on every PR. Each job only starts if the previous one passed: lint with ruff → unit tests → Great Expectations data validation → 1000-row smoke train. Blocks merge if any step fails.*

```yaml
# .github/workflows/pr.yaml
name: PR Checks
on: [pull_request]

jobs:
  lint-test:
    runs-on: ubuntu-latest
    steps:
    - uses: actions/checkout@v4
    - uses: actions/setup-python@v5
      with: { python-version: "3.11" }
    - run: pip install ruff pytest great_expectations xgboost feast
    - run: ruff check .
    - run: pytest tests/ -v

  data-check:
    runs-on: ubuntu-latest
    needs: lint-test
    steps:
    - uses: actions/checkout@v4
    - run: pip install great_expectations
    - run: python apps/data_prep/validate_data.py

  smoke-train:
    runs-on: ubuntu-latest
    needs: data-check
    steps:
    - uses: actions/checkout@v4
    - run: pip install xgboost scikit-learn pandas
    - run: python pipelines/smoke_train.py --rows 1000
```

*Trains XGBoost on 1000 rows in ~10 seconds. The only purpose is to catch import errors, data schema changes, or broken training code on every PR without waiting 30 minutes for a full training run. Asserts AUC > 0.5 as a basic sanity check (anything below 0.5 means something is fundamentally broken).*

```python
# pipelines/smoke_train.py
import argparse, pandas as pd, xgboost as xgb
from sklearn.model_selection import train_test_split
from sklearn.metrics import roc_auc_score

parser = argparse.ArgumentParser()
parser.add_argument("--rows", type=int, default=1000)
args = parser.parse_args()

df = pd.read_parquet("data/processed/features.parquet").head(args.rows)
X, y = df.drop(columns=["isFraud"]), df["isFraud"]
X_train, X_val, y_train, y_val = train_test_split(X, y, test_size=0.2)
model = xgb.XGBClassifier(n_estimators=10)
model.fit(X_train, y_train)
auc = roc_auc_score(y_val, model.predict_proba(X_val)[:, 1])
print(f"Smoke train AUC: {auc:.4f}")
assert auc > 0.5, "Smoke train AUC below 0.5 — something is wrong"
```

---

### Step 4.2 — GitHub Actions — Nightly Full Train + Eval Gate

*Scheduled nightly workflow that submits the KFP training pipeline with the current dataset hash and git SHA, waits for it to finish, then runs the eval gate to decide if the new model is good enough to ship.*

```yaml
# .github/workflows/nightly.yaml
name: Nightly Train
on:
  schedule: [{ cron: "0 2 * * *" }]

jobs:
  full-train:
    runs-on: self-hosted
    steps:
    - uses: actions/checkout@v4
    - name: Submit KFP pipeline
      run: |
        DATASET_HASH=$(md5sum data/raw/train_transaction.csv | cut -d' ' -f1)
        GIT_SHA=$(git rev-parse HEAD)
        python pipelines/submit_pipeline.py \
          --dataset-hash $DATASET_HASH \
          --git-sha $GIT_SHA

    - name: Eval gate — must beat champion by 0.5% AUC
      run: |
        python pipelines/eval_gate.py \
          --champion-name fraud-xgboost \
          --challenger-run-id ${{ env.NEW_RUN_ID }} \
          --min-auc-delta 0.005 \
          --max-segment-recall-drop 0.02
```

*Fetches the current Production model's AUC from MLflow, computes the delta against the newly trained challenger, and exits with code 1 (which fails the GitHub Actions job and blocks the deploy) if the challenger doesn't improve AUC by at least 0.5%. Prevents regressions from automatically shipping.*

```python
# pipelines/eval_gate.py
import mlflow, argparse, sys

parser = argparse.ArgumentParser()
parser.add_argument("--champion-name")
parser.add_argument("--challenger-run-id")
parser.add_argument("--min-auc-delta", type=float)
parser.add_argument("--max-segment-recall-drop", type=float)
args = parser.parse_args()

client = mlflow.MlflowClient("http://mlflow.mlflow.svc.cluster.local:5000")

champion = client.get_latest_versions(args.champion_name, stages=["Production"])[0]
champ_run = client.get_run(champion.run_id)
champ_auc = champ_run.data.metrics["val_roc_auc"]

challenger_run = client.get_run(args.challenger_run_id)
chal_auc = challenger_run.data.metrics["val_roc_auc"]

delta = chal_auc - champ_auc
print(f"Champion AUC: {champ_auc:.4f} | Challenger AUC: {chal_auc:.4f} | Delta: {delta:.4f}")

if delta < args.min_auc_delta:
    print(f"BLOCKED: challenger AUC improvement {delta:.4f} < required {args.min_auc_delta}")
    sys.exit(1)

print("PASSED: challenger promoted to staging")
```

---

### Step 4.3 — Supply Chain: SBOM + Scan + Sign + SLSA

*Full software supply chain pipeline that runs on every merge to main. In order: builds the Docker image → generates an SBOM (Software Bill of Materials — a manifest of every library in the image) with Syft → scans for known CVEs with Trivy and blocks on HIGH/CRITICAL → signs the image with Cosign via Sigstore (keyless, no private key to manage) → attaches the SBOM as an OCI attestation → generates SLSA Level 3 provenance. Kyverno then rejects any pod that tries to use an unsigned image.*

```yaml
# .github/workflows/build-push.yaml
name: Build and Sign
on:
  push:
    branches: [main]

jobs:
  build:
    runs-on: ubuntu-latest
    permissions:
      id-token: write
      contents: read
    steps:
    - uses: actions/checkout@v4

    - name: Set up Docker Buildx
      uses: docker/setup-buildx-action@v3

    - name: Build and push to Harbor
      uses: docker/build-push-action@v5
      with:
        context: apps/serving/
        push: true
        tags: harbor.local/fraud/serving:${{ github.sha }}
        cache-from: type=registry,ref=harbor.local/fraud/serving:buildcache
        cache-to: type=registry,ref=harbor.local/fraud/serving:buildcache,mode=max

    - name: Generate SBOM with Syft
      uses: anchore/sbom-action@v0
      with:
        image: harbor.local/fraud/serving:${{ github.sha }}
        format: spdx-json
        output-file: sbom.spdx.json

    - name: Scan with Trivy
      uses: aquasecurity/trivy-action@master
      with:
        image-ref: harbor.local/fraud/serving:${{ github.sha }}
        exit-code: 1
        severity: HIGH,CRITICAL

    - name: Sign with Cosign (keyless via Sigstore)
      uses: sigstore/cosign-installer@v3
    - run: |
        cosign sign --yes harbor.local/fraud/serving:${{ github.sha }}
        cosign attest --yes \
          --predicate sbom.spdx.json \
          --type spdxjson \
          harbor.local/fraud/serving:${{ github.sha }}

    - name: SLSA Provenance
      uses: slsa-framework/slsa-github-generator/.github/workflows/generator_container_slsa3.yml@v2.0.0
      with:
        image: harbor.local/fraud/serving
        digest: ${{ steps.build.outputs.digest }}
```

---

### Step 4.4 — Istio Canary Rollout

*Tells Istio's service mesh to split live traffic 95% to v1 (current model) and 5% to v2 (new model). To promote, update the weights to 75/25, commit, ArgoCD syncs, then 0/100. If metrics degrade at any step, revert the YAML.*

```yaml
# infra/argocd/fraud-serving/virtual-service.yaml
apiVersion: networking.istio.io/v1beta1
kind: VirtualService
metadata:
  name: fraud-serving
  namespace: fraud-serving
spec:
  hosts: [fraud-serving]
  http:
  - route:
    - destination:
        host: fraud-xgb-gpu-predictor
        subset: v1
      weight: 95
    - destination:
        host: fraud-xgb-gpu-predictor
        subset: v2
      weight: 5
```

Promote steps: 5% → 25% → 100% by updating the weights and committing. ArgoCD picks it up automatically.

---

## Sprint 5 — Monitoring + Drift + Auto-Retrain

**Goal:** Full observability stack + Evidently drift detection + Airflow auto-retrain trigger.

---

### Step 5.1 — Prometheus Dashboards

*Tells Prometheus to scrape the serving pods every 15 seconds by matching the `app: fraud-serving` label. Without this, Prometheus doesn't know those pods exist.*

```yaml
# infra/argocd/monitoring/serving-monitor.yaml
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: fraud-serving
  namespace: fraud-serving
spec:
  selector:
    matchLabels:
      app: fraud-serving
  endpoints:
  - port: metrics
    interval: 15s
```

*Declares the four custom Prometheus metrics the serving code will increment on each request. `prediction_confidence` is particularly important — a healthy bimodal distribution (spikes near 0 and 1) means the model is confident; a flat distribution means it's uncertain about everything, which is an early drift signal.*

```python
# apps/serving/metrics.py
from prometheus_client import Histogram, Counter, Gauge

prediction_latency = Histogram(
    "fraud_prediction_latency_seconds",
    "Prediction latency",
    buckets=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0],
)
prediction_confidence = Histogram(
    "fraud_prediction_confidence",
    "Model output probability",
    buckets=[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
)
feature_null_rate = Gauge("fraud_feature_null_rate", "Null rate per feature", ["feature_name"])
feature_store_degraded = Gauge("feature_store_degraded", "1 if feature store is unreachable")
```

```bash
helm install dcgm-exporter gpu-helm-charts/dcgm-exporter -n gpu-monitoring --create-namespace
```

Grafana dashboards to build:
- Row 1: RPS, p50/p95/p99 latency, error rate
- Row 2: Prediction confidence histogram (bimodal = healthy, flat = drifting)
- Row 3: Per-feature null rate over time
- Row 4: GPU utilization, VRAM usage, GPU temperature

---

### Step 5.2 — Evidently Drift Detection CronJob

*Compares the last 6 hours of serving logs against the 2-week clean baseline using PSI (Population Stability Index) per feature and Jensen-Shannon divergence on the prediction distribution. Saves an HTML report to NFS and pushes the raw PSI scores to Prometheus so the Airflow DAG can read them and decide whether to trigger retraining.*

```python
# apps/monitoring/drift_check.py
import pandas as pd
from evidently import ColumnMapping
from evidently.report import Report
from evidently.metric_preset import DataDriftPreset
from evidently.metrics import ColumnDriftMetric
import boto3, json
from datetime import datetime

reference = pd.read_parquet("/mnt/nfs/fraud/reference/baseline_2weeks.parquet")
current   = pd.read_parquet("/mnt/nfs/fraud/serving_logs/last_6h.parquet")

column_mapping = ColumnMapping(
    target="isFraud",
    prediction="predicted_proba",
    numerical_features=["TransactionAmt", "card_velocity_5m", "merchant_risk"],
)

report = Report(metrics=[
    DataDriftPreset(),
    ColumnDriftMetric(column_name="TransactionAmt"),
    ColumnDriftMetric(column_name="card_velocity_5m"),
    ColumnDriftMetric(column_name="merchant_risk"),
])

report.run(reference_data=reference, current_data=current, column_mapping=column_mapping)
report.save_html(f"/mnt/nfs/fraud/drift_reports/report_{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}.html")

results = report.as_dict()
for col in ["TransactionAmt", "card_velocity_5m", "merchant_risk"]:
    psi = results["metrics"][...]["drift_score"]
    print(f"{col} PSI: {psi:.4f}")
```

*Kubernetes CronJob that runs the drift_check.py script every 6 hours. 6h matches a realistic incident response cadence — real-time PSI on small windows is too noisy.*

```yaml
# infra/argocd/monitoring/evidently-cronjob.yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: evidently-drift-check
  namespace: fraud-monitoring
spec:
  schedule: "0 */6 * * *"
  jobTemplate:
    spec:
      template:
        spec:
          containers:
          - name: drift-check
            image: harbor.local/fraud/monitoring:latest
            command: ["python", "drift_check.py"]
            resources:
              limits: { cpu: "1", memory: "2Gi" }
          restartPolicy: OnFailure
```

---

### Step 5.3 — Airflow Auto-Retrain DAG

*Installs Airflow with KubernetesExecutor (each task runs in its own pod) and git-sync so DAG files are pulled directly from the repo — no manual file copy needed.*

```bash
helm install airflow apache-airflow/airflow -n airflow --create-namespace \
  --set executor=KubernetesExecutor \
  --set dags.gitSync.enabled=true \
  --set dags.gitSync.repo=https://github.com/karthikn1050/fraud-mlops \
  --set dags.gitSync.branch=main \
  --set dags.gitSync.subPath=pipelines/dags
```

*Airflow DAG that runs every 6 hours and reads the last 3 PSI values written to Redis by the Evidently job. If all 3 consecutive checks show PSI > 0.2 (sustained drift, not a one-off spike) AND no retrain happened in the last 24 hours (cooldown prevents runaway retrain loops), it triggers the KFP training pipeline. Otherwise it skips.*

```python
# pipelines/dags/drift_triggered_retrain.py
from airflow import DAG
from airflow.operators.python import PythonOperator, BranchPythonOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
from datetime import datetime, timedelta
import redis, json

DRIFT_THRESHOLD = 0.2
CONSECUTIVE_CHECKS_REQUIRED = 3
RETRAIN_COOLDOWN_HOURS = 24

with DAG(
    "drift_triggered_retrain",
    schedule_interval="0 */6 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
) as dag:

    def check_drift(**context):
        r = redis.Redis(host="redis.feast.svc.cluster.local")
        history = [float(x) for x in r.lrange("drift:psi:amount", -3, -1)]

        if len(history) < CONSECUTIVE_CHECKS_REQUIRED:
            return "skip_retrain"

        if all(v > DRIFT_THRESHOLD for v in history):
            last_retrain = r.get("retrain:last_timestamp")
            if last_retrain:
                last_dt = datetime.fromisoformat(last_retrain.decode())
                if (datetime.utcnow() - last_dt) < timedelta(hours=RETRAIN_COOLDOWN_HOURS):
                    print("Retrain cooldown active — skipping")
                    return "skip_retrain"
            return "trigger_retrain"

        return "skip_retrain"

    branch = BranchPythonOperator(task_id="check_drift", python_callable=check_drift)

    trigger = TriggerDagRunOperator(
        task_id="trigger_retrain",
        trigger_dag_id="fraud_kfp_training",
    )

    skip = PythonOperator(
        task_id="skip_retrain",
        python_callable=lambda: print("No drift — skipping retrain"),
    )

    branch >> [trigger, skip]
```

---

### Step 5.4 — Alert Calibration

**What:** Thresholds must come from data, not guesses.

*Reads 14 days of clean baseline data and computes mean + 3σ for each feature. These data-derived thresholds are what you put in the PrometheusRule. If someone asks "why 0.2 PSI?" you should say "3σ above baseline" — not "I picked a round number".*

```python
# notebooks/calibrate_alerts.ipynb
import pandas as pd, numpy as np

baseline = pd.read_parquet("/mnt/nfs/fraud/reference/baseline_2weeks.parquet")

for col in ["TransactionAmt", "card_velocity_5m"]:
    mean = baseline[col].mean()
    std  = baseline[col].std()
    threshold = mean + 3 * std
    print(f"{col}: mean={mean:.2f}  std={std:.2f}  alert_threshold={threshold:.2f}")
```

*Two Prometheus alerts: one fires immediately when the feature store is unreachable (critical — model is serving stale features); the other fires if the Evidently job hasn't run in 7 hours (warning — drift monitoring is blind).*

```yaml
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata:
  name: drift-alerts
  namespace: fraud-monitoring
spec:
  groups:
  - name: drift
    rules:
    - alert: FeatureStoreDegraded
      expr: feature_store_degraded == 1
      for: 2m
      labels: { severity: critical }
      annotations:
        summary: "Feature store unreachable — serving cached features"

    - alert: Evidently StalenessAlert
      expr: (time() - evidently_last_run_timestamp) > 25200
      for: 5m
      labels: { severity: warning }
      annotations:
        summary: "Evidently drift check has not run in >7 hours"
```

---

## Sprint 6 — A/B Testing + Compliance

**Goal:** Statistical A/B comparison of champion vs challenger; SHAP per prediction; compliance report.

---

### Step 6.1 — Istio 90/10 A/B Split

*Routes 90% of live traffic to the champion model and 10% to the challenger. Every prediction is tagged with the model version so the Spark job can split the labeled results by version for the statistical test.*

```yaml
# infra/argocd/fraud-serving/virtual-service-ab.yaml
apiVersion: networking.istio.io/v1beta1
kind: VirtualService
metadata:
  name: fraud-serving-ab
  namespace: fraud-serving
spec:
  hosts: [fraud-serving]
  http:
  - route:
    - destination:
        host: fraud-xgb-v1-predictor
        subset: champion
      weight: 90
    - destination:
        host: fraud-xgb-v2-predictor
        subset: challenger
      weight: 10
```

```python
# In serving code
response_headers = {"X-Model-Version": MODEL_VERSION}
# Log to Loki: {"transaction_id": ..., "model_version": ..., "prediction": ...}
```

---

### Step 6.2 — Nightly Spark Statistical Test

*Spark job that reads labeled prediction logs (next-day ground truth), splits rows by model_version, computes recall for champion vs challenger, runs a chi-squared test to check if the difference is statistically significant, and computes Cohen's h as the effect size. Posts to Slack only if p < 0.05 AND challenger recall is higher — avoids false winners.*

```python
# pipelines/ab_test_job.py
from pyspark.sql import SparkSession
from scipy.stats import chi2_contingency
import numpy as np

spark = SparkSession.builder.appName("ab-test").getOrCreate()

logs = spark.read.json("/mnt/nfs/fraud/serving_logs/labeled/").toPandas()

champion   = logs[logs["model_version"] == "v1"]
challenger = logs[logs["model_version"] == "v2"]

def cohens_h(p1, p2):
    return 2 * np.arcsin(np.sqrt(p1)) - 2 * np.arcsin(np.sqrt(p2))

champ_recall   = champion["isFraud"].sum() / len(champion[champion["predicted"] == 1])
chal_recall    = challenger["isFraud"].sum() / len(challenger[challenger["predicted"] == 1])
effect_size    = cohens_h(champ_recall, chal_recall)
print(f"Champion recall: {champ_recall:.4f} | Challenger recall: {chal_recall:.4f}")
print(f"Cohen's h: {effect_size:.4f}")

contingency = np.array([
    [champion["correct"].sum(), len(champion) - champion["correct"].sum()],
    [challenger["correct"].sum(), len(challenger) - challenger["correct"].sum()],
])
chi2, p_value, *_ = chi2_contingency(contingency)
print(f"p-value: {p_value:.4f}")

if p_value < 0.05 and chal_recall > champ_recall:
    print("RESULT: Challenger wins — post to Slack")
```

---

### Step 6.3 — SHAP Per Prediction with Immutable Audit Log

*For every prediction, computes SHAP values (how much each feature pushed the fraud score up or down) and writes the full record — features, prediction, SHAP values — to S3 with Object Lock COMPLIANCE mode. COMPLIANCE means not even the bucket owner can delete these records for 7 years. This satisfies regulatory audit requirements.*

```python
# apps/serving/explainability.py
import shap, xgboost as xgb, boto3, json
from datetime import datetime

explainer = shap.TreeExplainer(model)

def explain_and_store(features: dict, transaction_id: str, prediction: float):
    shap_values = explainer.shap_values(list(features.values()))
    record = {
        "transaction_id": transaction_id,
        "timestamp": datetime.utcnow().isoformat(),
        "prediction": prediction,
        "features": features,
        "shap_values": dict(zip(features.keys(), shap_values.tolist())),
    }
    s3 = boto3.client("s3")
    key = f"shap/{datetime.utcnow().strftime('%Y/%m/%d')}/{transaction_id}.json"
    s3.put_object(
        Bucket="fraud-audit",
        Key=key,
        Body=json.dumps(record),
        ObjectLockMode="COMPLIANCE",
        ObjectLockRetainUntilDate="2033-01-01T00:00:00Z",
    )
```

*Object Lock must be enabled at bucket creation time — you cannot add it later.*

```bash
aws s3api create-bucket --bucket fraud-audit --region us-east-1
aws s3api put-object-lock-configuration \
  --bucket fraud-audit \
  --object-lock-configuration '{"ObjectLockEnabled":"Enabled","Rule":{"DefaultRetention":{"Mode":"COMPLIANCE","Years":7}}}'
```

---

## Sprint 7 — LLM Co-Pilot

**Goal:** Analyst can ask questions about flagged transactions and get grounded, guardrailed answers.

---

### Step 7.1 — Deploy Qdrant

```bash
helm repo add qdrant https://qdrant.github.io/qdrant-helm
helm install qdrant qdrant/qdrant -n llm --create-namespace \
  --set persistence.size=50Gi \
  --set persistence.storageClassName=nfs-client
```

*Creates the Qdrant vector collection with tuned HNSW graph parameters. M=16 controls graph connectivity (higher = better recall, more memory). efConstruction=200 is the build-time search depth (higher = better quality index, slower to build). INT8 scalar quantization reduces VRAM usage by ~4x with <3% recall loss at these settings.*

```python
# apps/copilot/setup_qdrant.py
from qdrant_client import QdrantClient
from qdrant_client.models import VectorParams, Distance, HnswConfigDiff, ScalarQuantizationConfig, ScalarType

client = QdrantClient(host="qdrant.llm.svc.cluster.local", port=6333)

client.create_collection(
    collection_name="fraud_cases",
    vectors_config=VectorParams(size=1024, distance=Distance.COSINE),
    hnsw_config=HnswConfigDiff(m=16, ef_construct=200),
    quantization_config=ScalarQuantizationConfig(
        type=ScalarType.INT8,
        quantile=0.99,
        always_ram=True,
    ),
)
```

---

### Step 7.2 — Recall@k Benchmark (commit this report)

*Measures the accuracy cost of INT8 quantization by running 100 test queries twice: once with exact FP32 brute-force search (ground truth) and once with the approximate INT8 HNSW index. Recall@10 = fraction of the true top-10 results that the approximate search also returned. Target >0.95. If lower, increase `ef_construct` or raise the quantization `quantile`.*

```python
# notebooks/qdrant_recall_benchmark.ipynb
from qdrant_client import QdrantClient
import numpy as np

client = QdrantClient(host="qdrant.llm.svc.cluster.local", port=6333)

test_vectors = np.random.randn(1000, 1024).astype(np.float32)

def exact_search(vec, k=10):
    return client.search("fraud_cases", vec.tolist(), limit=k, params={"exact": True})

def approx_search(vec, k=10):
    return client.search("fraud_cases", vec.tolist(), limit=k)

recalls = []
for vec in test_vectors[:100]:
    gt_ids     = {r.id for r in exact_search(vec, k=10)}
    approx_ids = {r.id for r in approx_search(vec, k=10)}
    recalls.append(len(gt_ids & approx_ids) / 10)

print(f"Recall@10 (INT8 vs FP32): {np.mean(recalls):.4f}")
```

```bash
jupyter nbconvert --to html notebooks/qdrant_recall_benchmark.ipynb
mv notebooks/qdrant_recall_benchmark.html reports/recall_benchmark_$(date +%Y-%m-%d).html
git add reports/recall_benchmark*.html
```

---

### Step 7.3 — Embedding + Hybrid Retrieval

*For a given analyst question: embeds the query with e5-large-v2 (semantic/dense search), retrieves top-20 from Qdrant; also retrieves top-20 from BM25 (keyword/sparse search). Merges both candidate sets into a union, then runs a CrossEncoder reranker on all candidates to get the final top-5. Hybrid search catches both exact keyword matches (BM25) and semantic matches (dense) that neither alone would get.*

```python
# apps/copilot/retrieval.py
from sentence_transformers import SentenceTransformer, CrossEncoder
from qdrant_client import QdrantClient
from rank_bm25 import BM25Okapi
import numpy as np

dense_model  = SentenceTransformer("intfloat/e5-large-v2")
reranker     = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
qdrant       = QdrantClient(host="qdrant.llm.svc.cluster.local", port=6333)

corpus_texts = [...]

def retrieve(query: str, top_k: int = 5) -> list[str]:
    dense_vec  = dense_model.encode(f"query: {query}").tolist()
    dense_hits = qdrant.search("fraud_cases", dense_vec, limit=20)

    bm25      = BM25Okapi([doc.split() for doc in corpus_texts])
    bm25_hits = bm25.get_top_n(query.split(), corpus_texts, n=20)

    candidates = list({h.payload["text"] for h in dense_hits} | set(bm25_hits))

    pairs  = [(query, c) for c in candidates]
    scores = reranker.predict(pairs)
    ranked = sorted(zip(scores, candidates), reverse=True)

    return [doc for _, doc in ranked[:top_k]]
```

---

### Step 7.4 — vLLM Deployment

*Deploys Llama-3.1-8B-Instruct with AWQ 4-bit quantization on the GPU node. `--enable-prefix-caching` reuses KV-cache across requests that share a common system prompt (like the analyst instructions) — significant throughput gain. `--max-num-seqs 64` controls max concurrent in-flight requests.*

```yaml
# infra/argocd/llm/vllm-deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: vllm-server
  namespace: llm
spec:
  replicas: 1
  template:
    spec:
      containers:
      - name: vllm
        image: vllm/vllm-openai:latest
        args:
        - --model=meta-llama/Llama-3.1-8B-Instruct
        - --quantization=awq
        - --enable-prefix-caching
        - --max-num-seqs=64
        - --gpu-memory-utilization=0.85
        resources:
          limits:
            nvidia.com/gpu: "1"
            memory: "24Gi"
        env:
        - name: HF_TOKEN
          valueFrom:
            secretKeyRef:
              name: hf-secret
              key: token
      nodeSelector:
        gpu: "true"
      tolerations:
      - key: gpu
        operator: Exists
        effect: NoSchedule
```

---

### Step 7.5 — LangGraph Agent with Guardrails

*LangGraph state machine with three explicit nodes: (1) retrieve context from Qdrant, (2) generate an answer using vLLM via the LiteLLM router, (3) scrub PII from the answer and check faithfulness. LangGraph's explicit graph gives durable state and replay — if the generate step crashes, the graph can restart from the retrieve output instead of re-fetching context.*

```python
# apps/copilot/agent.py
from langgraph.graph import StateGraph, END
from litellm import completion
from typing import TypedDict
import re

class AgentState(TypedDict):
    query: str
    context: list[str]
    answer: str
    flagged: bool

def retrieve_node(state: AgentState) -> AgentState:
    state["context"] = retrieve(state["query"])
    return state

def generate_node(state: AgentState) -> AgentState:
    context_str = "\n\n".join(state["context"])
    prompt = f"""You are a fraud analyst assistant. Answer based only on the context below.
Context:
{context_str}

Question: {state['query']}
Answer:"""

    response = completion(
        model="openai/fraud-copilot",
        messages=[{"role": "user", "content": prompt}],
        api_base="http://vllm-server.llm.svc.cluster.local:8000/v1",
    )
    state["answer"] = response.choices[0].message.content
    return state

def guardrail_node(state: AgentState) -> AgentState:
    answer = state["answer"]
    answer = re.sub(r"\b\d{16}\b", "[CARD-REDACTED]", answer)
    answer = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[SSN-REDACTED]", answer)
    # Faithfulness: cosine similarity between answer and context — flag if < 0.5
    state["answer"] = answer
    return state

graph = StateGraph(AgentState)
graph.add_node("retrieve", retrieve_node)
graph.add_node("generate", generate_node)
graph.add_node("guardrail", guardrail_node)
graph.set_entry_point("retrieve")
graph.add_edge("retrieve", "generate")
graph.add_edge("generate", "guardrail")
graph.add_edge("guardrail", END)

app = graph.compile()
```

*Routes all model calls through LiteLLM. Primary: your self-hosted vLLM. Fallback: Claude Haiku via Anthropic API. Zero code change to switch — update this YAML and restart.*

```yaml
# apps/copilot/litellm_config.yaml
model_list:
  - model_name: fraud-copilot
    litellm_params:
      model: openai/meta-llama/Llama-3.1-8B-Instruct
      api_base: http://vllm-server.llm.svc.cluster.local:8000/v1
      api_key: none

  - model_name: fraud-copilot  # fallback
    litellm_params:
      model: anthropic/claude-haiku-4-5-20251001
      api_key: os.environ/ANTHROPIC_API_KEY
```

---

## Sprint 8 — Edge Inference Path

**Goal:** ONNX-quantized model on AWS Greengrass, predictions flow back through Azure IoT Hub.

---

### Step 8.1 — Export Model to ONNX + INT8 Quantize

*Converts the XGBoost model from its native format to ONNX (universal runtime format that runs on ARM CPUs, Jetson, etc), then applies INT8 dynamic quantization to reduce model size from ~20MB to ~5MB. Runs a quick shape check with random inputs to confirm the quantized model still produces valid outputs before signing and shipping it to the edge.*

```python
# companion-edge/export_onnx.py
import xgboost as xgb
import numpy as np
from skl2onnx import convert_sklearn
from skl2onnx.common.data_types import FloatTensorType
from onnxruntime.quantization import quantize_dynamic, QuantType

model = xgb.XGBClassifier()
model.load_model("model.json")

initial_type = [("input", FloatTensorType([None, 28]))]
onnx_model = convert_sklearn(model, initial_types=initial_type)
with open("fraud_model.onnx", "wb") as f:
    f.write(onnx_model.SerializeToString())

quantize_dynamic("fraud_model.onnx", "fraud_model_int8.onnx", weight_type=QuantType.QInt8)

import onnxruntime as ort
sess = ort.InferenceSession("fraud_model_int8.onnx")
test_input = np.random.randn(100, 28).astype(np.float32)
result = sess.run(None, {"input": test_input})
print(f"ONNX INT8 output shape: {result[0].shape}")
print(f"Model size: {os.path.getsize('fraud_model_int8.onnx') / 1024:.1f} KB")
```

---

### Step 8.2 — Sign Artifact with Cosign

*Signs the ONNX model binary with Cosign so the Greengrass component can verify the model hasn't been tampered with between your NFS/S3 and the edge device. Without this, a compromised network path could swap your model.*

```bash
cosign sign-blob fraud_model_int8.onnx \
  --key cosign.key \
  --output-signature fraud_model_int8.onnx.sig

cosign verify-blob fraud_model_int8.onnx \
  --key cosign.pub \
  --signature fraud_model_int8.onnx.sig
```

---

### Step 8.3 — AWS Greengrass v2 Component

*The Greengrass component recipe defines how to install, run, and recover the inference server on the edge device. Install pulls onnxruntime and paho-mqtt. Run starts the Python inference loop. Recover is called automatically by Greengrass if the process crashes — it invokes rollback.py to flip back to the previous version.*

```json
// companion-edge/greengrass/recipes/com.fraud.inference-1.0.0.json
{
  "RecipeFormatVersion": "2020-01-25",
  "ComponentName": "com.fraud.inference",
  "ComponentVersion": "1.0.0",
  "ComponentType": "aws.greengrass.generic",
  "ComponentDescription": "INT8 ONNX fraud model — local inference",
  "ComponentPublisher": "fraud-team",
  "Lifecycle": {
    "Install": { "Script": "pip3 install onnxruntime paho-mqtt" },
    "Run":     { "Script": "python3 {artifacts:path}/inference_server.py" },
    "Recover": { "Script": "python3 {artifacts:path}/rollback.py" }
  },
  "Artifacts": [
    { "URI": "s3://fraud-edge-artifacts/com.fraud.inference/1.0.0/fraud_model_int8.onnx", "Unarchive": "NONE", "Permission": { "Read": "OWNER" } },
    { "URI": "s3://fraud-edge-artifacts/com.fraud.inference/1.0.0/inference_server.py",   "Unarchive": "NONE" }
  ]
}
```

*The binary that runs on the Raspberry Pi or Jetson. Subscribes to `fraud/transactions` on the local Greengrass MQTT broker, runs the ONNX INT8 model on each incoming transaction, and publishes the fraud probability + device ID to `fraud/predictions`. Works fully offline — no internet call is needed to make a prediction. Azure IoT Hub collects the results when connectivity is available.*

```python
# companion-edge/greengrass/artifacts/inference_server.py
import onnxruntime as ort
import paho.mqtt.client as mqtt
import json, time, numpy as np, os

sess   = ort.InferenceSession("/greengrass/v2/artifacts/com.fraud.inference/1.0.0/fraud_model_int8.onnx")
client = mqtt.Client()
client.connect("localhost", 8883)

def infer(features: list) -> float:
    inp = np.array(features, dtype=np.float32).reshape(1, -1)
    result = sess.run(None, {"input": inp})
    return float(result[0][0][1])

def on_message(client, userdata, msg):
    payload  = json.loads(msg.payload)
    features = payload["features"]
    pred     = infer(features)
    client.publish("fraud/predictions", json.dumps({
        "transaction_id": payload["transaction_id"],
        "prediction":     pred,
        "model_version":  "1.0.0",
        "device_id":      os.environ["AWS_IOT_THING_NAME"],
        "timestamp":      int(time.time() * 1000),
    }))

client.subscribe("fraud/transactions")
client.on_message = on_message
client.loop_forever()
```

*Called by the Greengrass Recover lifecycle hook when the inference server crashes. Tells the Greengrass CLI to restart the previous component version. No network call needed — the device keeps N-1 model versions locally for exactly this scenario.*

```python
# companion-edge/greengrass/artifacts/rollback.py
import os, subprocess
subprocess.run(["greengrass-cli", "component", "restart",
                "--names", "com.fraud.inference",
                "--version", os.environ.get("PREVIOUS_VERSION", "0.9.0")])
```

---

### Step 8.4 — Azure IoT Hub → Event Hubs → Warehouse

Architecture:
```
Edge device MQTT
  → AWS IoT Core MQTT bridge
    → Lambda/Greengrass MQTT connector
      → Azure IoT Hub (via AMQP bridge or direct SDK)
        → Event Hubs (built-in endpoint)
          → Azure Stream Analytics job
            → ADLS Gen2 / unified warehouse table
```

```bash
az iot hub create --name fraud-edge-hub --resource-group fraud-rg --sku S1
az iot hub device-identity create --hub-name fraud-edge-hub --device-id rpi-edge-01
az eventhubs namespace create --name fraud-events --resource-group fraud-rg --sku Standard
```

*Stream Analytics SQL job that reads every prediction message arriving from edge devices via IoT Hub and writes it to the unified warehouse table alongside cloud predictions. `TIMESTAMP BY timestamp` uses the event's own timestamp (not arrival time) so windowed queries across edge and cloud data align correctly.*

```sql
SELECT
    IoTHub.IoTHub.ConnectionDeviceId AS device_id,
    transaction_id,
    prediction,
    model_version,
    System.Timestamp() AS processed_at,
    timestamp AS event_time
INTO   [unified-warehouse]
FROM   [fraud-edge-hub]
TIMESTAMP BY timestamp
```

---

## Sprint 9 — Chaos Drills + Polish

**Goal:** Prove the system handles failures gracefully. Each drill becomes a STAR story.

---

### Drill 1 — Redis Pod Deleted During Load

*Deletes the Redis pod while a k6 load test is running to verify that serving falls back to cached features and that the `feature_store_degraded` Prometheus metric fires within 15 seconds. If you see it fallback silently with no metric, the alert will never page anyone in production.*

```bash
k6 run reports/loadtest.js &
kubectl delete pod -n feast redis-0

kubectl exec -n fraud-monitoring prometheus-0 -- \
  promtool query instant http://localhost:9090 'feature_store_degraded'

kubectl logs -n fraud-serving -l app=fraud-serving --tail=50 | grep -i "fallback\|cache\|degraded"
```

---

### Drill 2 — NaN Injected Into Feature

*Directly writes "NaN" into a Redis key for a test card's velocity feature, bypassing the normal write path. Used to verify the serving validation catches bad feature values and replaces them with safe defaults rather than passing NaN into XGBoost (which would produce undefined output).*

```python
# inject_nan.py
import redis
r = redis.Redis(host="<redis-host>")
r.set("fraud:card_123:card_velocity_5m", "NaN")
```

*The validation function that must exist in your serving code before you run the drill. Checks every feature for None or NaN and substitutes a safe default, incrementing a Prometheus counter per feature so you can track how often this happens in production.*

```python
def validate_features(features: dict) -> dict:
    for key, value in features.items():
        if value is None or (isinstance(value, float) and np.isnan(value)):
            FEATURE_NULL_COUNTER.labels(feature=key).inc()
            features[key] = FEATURE_DEFAULTS[key]
    return features
```

---

### Drill 3 — GPU Pod Killed Mid-Inference

*Deletes the GPU serving pod while it's under load, then watches how quickly HPA replaces it and p99 latency recovers. Target: back to normal in under 60 seconds. If it takes longer, investigate readiness probe tuning or HPA min-replicas setting.*

```bash
kubectl delete pod -n fraud-serving -l serving.kserve.io/inferenceservice=fraud-xgb-gpu
kubectl get hpa -n fraud-serving -w
```

---

### Drill 5 — Eval Gate Blocks Worse Challenger

*Trains an intentionally bad model by shuffling labels (so the model learns noise), then pushes it through the nightly pipeline to confirm the eval gate script exits with code 1 and the GitHub Actions job fails — preventing it from ever reaching ArgoCD.*

```bash
python pipelines/train_bad_model.py --shuffle-labels true
# The eval gate script should exit 1 and block the GitHub Actions job
```

---

### Post-Mortem Doc Template

*After one drill, write this document in the repo. This is what interviewers mean when they ask "tell me about an incident." A written blameless post-mortem shows senior engineering maturity.*

```markdown
# Post-Mortem: [Incident Name]

**Date:** 2026-MM-DD | **Duration:** HH:MM – HH:MM UTC | **Severity:** P2

## Summary
One paragraph: what broke, what the user impact was, how it was resolved.

## Timeline
| Time (UTC) | Event |
|---|---|
| 10:00    | Redis pod deleted as part of chaos drill |
| 10:00:15 | feature_store_degraded metric fires |
| 10:00:45 | PagerDuty alert triggered |
| 10:01:10 | Serving pods switch to cached features |
| 10:05:00 | Redis pod rescheduled by Kubernetes |
| 10:06:30 | feature_store_degraded clears |

## Contributing Factors
- Redis pod has no PodDisruptionBudget (root cause)
- Feature fallback cache had 5-minute TTL (mitigated severity)

## What Went Well
- Automatic fallback to cached features worked as designed
- Alert fired within 15 seconds

## Action Items
| Action | Owner | Due Date |
|---|---|---|
| Add PodDisruptionBudget to Redis | Karthi | 2026-MM-DD |
| Increase cache TTL to 15 minutes | Karthi | 2026-MM-DD |

## Blameless Statement
This was a system design gap, not human error.
```

---

## Companion — Distributed Training (1 weekend)

**Goal:** Fine-tune e5-large-v2 with PyTorch DDP; use embeddings in Sprint 7 co-pilot.

*Fine-tunes the e5-large-v2 embedding model across 2 GPU processes using PyTorch DDP. `setup()` initializes the NCCL process group — NCCL is the GPU communication backend that synchronizes gradients across processes after each backward pass. `DDP(model)` wraps the model so it automatically averages gradients across all ranks. Only rank-0 logs to MLflow to avoid duplicate run entries. If you only have 1 GPU, run 2 processes on it — the orchestration story is what matters, not perfect bandwidth.*

```python
# companion-distributed-training/train_ddp.py
import os
import torch
import torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel as DDP
from transformers import AutoModel, AutoTokenizer
import mlflow

def setup(rank, world_size):
    os.environ["MASTER_ADDR"] = "localhost"
    os.environ["MASTER_PORT"] = "12355"
    dist.init_process_group("nccl", rank=rank, world_size=world_size)
    torch.cuda.set_device(rank)

def train(rank, world_size):
    setup(rank, world_size)

    mlflow.set_tracking_uri("http://mlflow.mlflow.svc.cluster.local:5000")
    if rank == 0:
        mlflow.set_experiment("e5-large-finetune")

    tokenizer = AutoTokenizer.from_pretrained("intfloat/e5-large-v2")
    model     = AutoModel.from_pretrained("intfloat/e5-large-v2").cuda(rank)
    model     = DDP(model, device_ids=[rank])

    # ... training loop

    if rank == 0:
        mlflow.pytorch.log_model(model.module, "e5-large-finetuned")

if __name__ == "__main__":
    world_size = torch.cuda.device_count()
    torch.multiprocessing.spawn(train, args=(world_size,), nprocs=world_size, join=True)
```

*NCCL bandwidth test. Run this before training to get the baseline all-reduce throughput on your fabric (Ethernet vs IB vs NVLink). The output numbers (bus bandwidth in GBps, algorithm bandwidth) are what interviewers expect when they ask "what did your distributed training achieve?"*

```bash
git clone https://github.com/NVIDIA/nccl-tests
cd nccl-tests && make
NCCL_DEBUG=INFO ./build/all_reduce_perf -b 8 -e 256M -f 2 -g 1
# Record: bus bandwidth (GBps), algbw — these are your interview numbers
```

*These four flags make training bit-for-bit reproducible across runs. Know them even if you don't enable them in production (they slow things down) — interviewers ask about determinism specifically.*

```python
import torch
torch.backends.cudnn.deterministic = True
torch.backends.cudnn.benchmark = False
os.environ["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
torch.use_deterministic_algorithms(True)
```

---

## Portfolio Packet — Final Checklist

### 5 Numbers to Memorize (fill in after load test)
| Metric | Value |
|---|---|
| p95 cloud latency | TBD ms |
| p95 edge latency | TBD ms |
| Peak RPS achieved | TBD |
| Drift → retrain cycle time | TBD minutes |
| Monthly fully-loaded cost | $TBD |

### 60-Second Pitch (memorize word for word)
> "I built an end-to-end fraud detection MLOps platform on bare-metal Kubernetes — features served from Feast on Redis, model trained via Kubeflow Pipelines and tracked in MLflow, served on KServe with Triton, monitored by Evidently for drift, automated GitOps deploys via ArgoCD, an ONNX-quantized variant deployed to AWS Greengrass edge devices syncing predictions back through Azure IoT Hub, and a RAG-based investigator co-pilot using vLLM for analyst Q&A on flagged transactions."

### Repo README Must Have
- [ ] One-paragraph pitch
- [ ] Architecture diagram (PNG — not ASCII)
- [ ] Tech list with exact versions
- [ ] "How to run on bare metal K8s" instructions
- [ ] Screenshots: Grafana, MLflow, ArgoCD app tree, KFP pipeline graph, Evidently HTML report, Marquez lineage view
- [ ] Link to 15-minute demo video
- [ ] Cost model spreadsheet
- [ ] STRIDE threat model doc
- [ ] Production post-mortem doc
- [ ] Load test report
- [ ] Recall@k benchmark report
- [ ] "Limitations and threats to validity" section

---

*Follow sprints in order. Sprint 5 and Sprint 7 are the heaviest — budget two weekends each. Do NOT skip Sprint 8 (Edge Path) — it is your primary differentiator.*

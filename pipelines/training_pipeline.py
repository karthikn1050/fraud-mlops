import kfp
from kfp import dsl
from kfp.dsl import component, Output, Input, Dataset, Model, Metrics, Artifact


@component(
    base_image="fraud-feature-store:1.0.0",
    packages_to_install=["openlineage-client"],
)
def data_prep(output_dataset: Output[Dataset], dataset_hash: str):
    from feast import FeatureStore
    import pandas as pd

    store = FeatureStore(repo_path="/app/feature_store")

    tx = pd.read_parquet("/app/feature_store/data/transactions.parquet")
    entity_df = tx[["TransactionID", "event_timestamp"]].copy()

    features = store.get_historical_features(
        entity_df=entity_df,
        features=[
            "transaction_features:TransactionAmt",
            "transaction_features:ProductCD",
            "transaction_features:card1",
            "transaction_features:card2",
            "transaction_features:card3",
            "transaction_features:card5",
            "transaction_features:addr1",
            "transaction_features:addr2",
            "transaction_features:dist1",
            "transaction_features:P_emaildomain",
            "transaction_features:R_emaildomain",
            "transaction_features:C1",
            "transaction_features:C2",
            "transaction_features:C6",
            "transaction_features:C7",
            "transaction_features:C9",
            "transaction_features:C11",
            "transaction_features:C13",
            "transaction_features:C14",
            "transaction_features:D1",
            "transaction_features:D4",
            "transaction_features:D10",
            "transaction_features:D15",
            "transaction_features:M4",
            "transaction_features:M6",
            "transaction_features:V12",
            "transaction_features:V13",
            "transaction_features:V14",
            "transaction_features:V17",
            "transaction_features:V20",
            "transaction_features:V29",
            "transaction_features:V30",
            "transaction_features:V33",
            "transaction_features:V34",
            "transaction_features:isFraud",
            "identity_features:id_01",
            "identity_features:id_02",
            "identity_features:id_05",
            "identity_features:id_06",
            "identity_features:id_11",
            "identity_features:id_13",
            "identity_features:id_17",
            "identity_features:id_19",
            "identity_features:id_20",
            "identity_features:DeviceType",
        ],
    ).to_df()

    for col in features.select_dtypes("object").columns:
        features[col] = features[col].astype("category").cat.codes

    features = features.drop(columns=["TransactionID", "event_timestamp"])
    features.to_parquet(output_dataset.path, index=False)

    import os, uuid, datetime
    if os.getenv("OPENLINEAGE_URL"):
        from openlineage.client import OpenLineageClient
        from openlineage.client.run import RunEvent, RunState, Run, Job, InputDataset, OutputDataset
        OpenLineageClient.from_environment().emit(RunEvent(
            eventType=RunState.COMPLETE,
            eventTime=datetime.datetime.utcnow().isoformat() + "Z",
            run=Run(runId=str(uuid.uuid4())),
            job=Job(namespace="fraud-kfp", name="data_prep"),
            producer="https://github.com/karthikn1050/fraud-mlops",
            inputs=[
                InputDataset(namespace="feast", name="transaction_features"),
                InputDataset(namespace="feast", name="identity_features"),
            ],
            outputs=[OutputDataset(namespace="fraud", name=f"features/{dataset_hash}")],
        ))


@component(
    base_image="python:3.11",
    packages_to_install=["xgboost", "mlflow", "scikit-learn", "openlineage-client"],
)
def train(
    input_dataset: Input[Dataset],
    model_output: Output[Model],
    metrics_output: Output[Metrics],
    dataset_hash: str,
    git_sha: str,
) -> str:
    import xgboost as xgb
    import mlflow
    import pandas as pd
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import roc_auc_score

    mlflow.set_tracking_uri("http://mlflow.mlflow.svc.cluster.local:80")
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
        run_id = run.info.run_id

    model.save_model(model_output.path)

    import os, uuid, datetime
    if os.getenv("OPENLINEAGE_URL"):
        from openlineage.client import OpenLineageClient
        from openlineage.client.run import RunEvent, RunState, Run, Job, InputDataset, OutputDataset
        OpenLineageClient.from_environment().emit(RunEvent(
            eventType=RunState.COMPLETE,
            eventTime=datetime.datetime.utcnow().isoformat() + "Z",
            run=Run(runId=str(uuid.uuid4())),
            job=Job(namespace="fraud-kfp", name="train"),
            producer="https://github.com/karthikn1050/fraud-mlops",
            inputs=[InputDataset(namespace="fraud", name=f"features/{dataset_hash}")],
            outputs=[OutputDataset(namespace="fraud", name=f"fraud-xgboost/candidate/{git_sha}")],
        ))

    return run_id


@component(
    base_image="python:3.11",
    packages_to_install=["mlflow", "xgboost", "openlineage-client"],
)
def register(
    model_input: Input[Model],
    metrics_input: Input[Metrics],
    dataset_hash: str,
    git_sha: str,
    run_id: str,
):
    import mlflow

    mlflow.set_tracking_uri("http://mlflow.mlflow.svc.cluster.local:80")
    auc = metrics_input.metadata["val_roc_auc"]

    if auc < 0.85:
        raise ValueError(f"Model AUC {auc:.4f} below minimum threshold 0.85")

    result = mlflow.register_model(
        model_uri=f"runs:/{run_id}/model",
        name="fraud-xgboost",
        tags={"dataset_hash": dataset_hash, "git_sha": git_sha},
    )
    print(f"Registered version: {result.version}")

    import os, uuid, datetime
    if os.getenv("OPENLINEAGE_URL"):
        from openlineage.client import OpenLineageClient
        from openlineage.client.run import RunEvent, RunState, Run, Job, InputDataset, OutputDataset
        OpenLineageClient.from_environment().emit(RunEvent(
            eventType=RunState.COMPLETE,
            eventTime=datetime.datetime.utcnow().isoformat() + "Z",
            run=Run(runId=str(uuid.uuid4())),
            job=Job(namespace="fraud-kfp", name="register"),
            producer="https://github.com/karthikn1050/fraud-mlops",
            inputs=[InputDataset(namespace="fraud", name=f"fraud-xgboost/candidate/{git_sha}")],
            outputs=[OutputDataset(namespace="fraud", name=f"fraud-xgboost/v{result.version}")],
        ))


@component(
    base_image="python:3.11",
    packages_to_install=[
        "shap==0.45.1", "xgboost==2.0.3", "jinja2==3.1.4",
        "scikit-learn", "pandas", "pyarrow", "openlineage-client",
    ],
)
def generate_model_card(
    model_input: Input[Model],
    input_dataset: Input[Dataset],
    metrics_input: Input[Metrics],
    card_output: Output[Artifact],
    dataset_hash: str,
    git_sha: str,
):
    import xgboost as xgb
    import pandas as pd
    import shap
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import precision_score, recall_score
    from jinja2 import Template

    model = xgb.XGBClassifier()
    model.load_model(model_input.path)

    df = pd.read_parquet(input_dataset.path)
    X = df.drop(columns=["isFraud"])
    y = df["isFraud"]
    _, X_val, _, y_val = train_test_split(X, y, test_size=0.2, stratify=y, random_state=42)
    val_df = X_val.copy()
    val_df["isFraud"] = y_val.values
    val_df["pred"] = (model.predict_proba(X_val)[:, 1] >= 0.5).astype(int)

    buckets = [
        ("<$100",      val_df["TransactionAmt"] < 100),
        ("$100–$1000", (val_df["TransactionAmt"] >= 100) & (val_df["TransactionAmt"] <= 1000)),
        (">$1000",     val_df["TransactionAmt"] > 1000),
    ]
    fairness_rows = []
    for label, mask in buckets:
        subset = val_df[mask]
        if subset["isFraud"].sum() == 0:
            fairness_rows.append({"bucket": label, "n": len(subset), "precision": "n/a", "recall": "n/a"})
            continue
        p = precision_score(subset["isFraud"], subset["pred"], zero_division=0)
        r = recall_score(subset["isFraud"], subset["pred"], zero_division=0)
        fairness_rows.append({"bucket": label, "n": len(subset), "precision": f"{p:.3f}", "recall": f"{r:.3f}"})

    explainer = shap.TreeExplainer(model)
    sample = X_val.sample(min(500, len(X_val)), random_state=42)
    shap_values = explainer.shap_values(sample)
    mean_abs = pd.Series(abs(shap_values).mean(axis=0), index=X_val.columns)
    top_features = mean_abs.nlargest(10).index.tolist()

    overall_auc = metrics_input.metadata.get("val_roc_auc", "N/A")

    template = Template("""\
# Model Card — Fraud Detection XGBoost

## Model Details
- **Type:** XGBoost Classifier
- **Training data hash:** `{{ dataset_hash }}`
- **Code SHA:** `{{ git_sha }}`
- **Overall val ROC-AUC:** {{ overall_auc }}

## Features Used (top 10 by SHAP importance)
{% for f in top_features %}- {{ f }}
{% endfor %}
## Intended Use
Flag transactions for **human review**. Not for automated blocking without human approval.

## Fairness — Metrics by Transaction-Amount Bucket
| Amount Bucket | N (val) | Precision | Recall |
|---|---|---|---|
{% for row in fairness_rows %}| {{ row.bucket }} | {{ row.n }} | {{ row.precision }} | {{ row.recall }} |
{% endfor %}
## Known Limitations
- Trained on IEEE-CIS data (2017); distribution shift expected for newer merchant categories.
- Velocity features (`card_velocity_5m`) computed at training time may lag in streaming inference.
- Class imbalance (~3.5 % fraud) means low-volume buckets have high variance metrics.
""")

    content = template.render(
        dataset_hash=dataset_hash,
        git_sha=git_sha,
        overall_auc=overall_auc,
        top_features=top_features,
        fairness_rows=fairness_rows,
    )

    card_output.path = card_output.path + ".md"
    with open(card_output.path, "w") as f:
        f.write(content)

    import os, uuid, datetime
    if os.getenv("OPENLINEAGE_URL"):
        from openlineage.client import OpenLineageClient
        from openlineage.client.run import RunEvent, RunState, Run, Job, InputDataset, OutputDataset
        OpenLineageClient.from_environment().emit(RunEvent(
            eventType=RunState.COMPLETE,
            eventTime=datetime.datetime.utcnow().isoformat() + "Z",
            run=Run(runId=str(uuid.uuid4())),
            job=Job(namespace="fraud-kfp", name="generate_model_card"),
            producer="https://github.com/karthikn1050/fraud-mlops",
            inputs=[
                InputDataset(namespace="fraud", name=f"features/{dataset_hash}"),
                InputDataset(namespace="fraud", name=f"fraud-xgboost/candidate/{git_sha}"),
            ],
            outputs=[OutputDataset(namespace="fraud", name=f"model_card/{git_sha}")],
        ))


@dsl.pipeline(name="fraud-training-pipeline")
def training_pipeline(dataset_hash: str, git_sha: str):
    prep = data_prep(dataset_hash=dataset_hash)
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
        run_id=trained.outputs["Output"],
    )
    generate_model_card(
        model_input=trained.outputs["model_output"],
        input_dataset=prep.outputs["output_dataset"],
        metrics_input=trained.outputs["metrics_output"],
        dataset_hash=dataset_hash,
        git_sha=git_sha,
    )


kfp.compiler.Compiler().compile(training_pipeline, "pipelines/training_pipeline.yaml")

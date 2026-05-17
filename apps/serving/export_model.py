"""
Step 3.2 — Export trained XGBoost model to Triton FIL format.

Pulls the Production-staged model from MLflow Registry and writes it to
model_repo/fraud-xgb/1/xgboost.model, which is the path Triton expects.

Usage:
  python apps/serving/export_model.py                         # from MLflow Registry
  python apps/serving/export_model.py --local-model model.json  # from local file
"""
import argparse
import os
from pathlib import Path

MODEL_REPO_PATH = Path("model_repo/fraud-xgb/1")
OUTPUT_PATH = MODEL_REPO_PATH / "xgboost.model"


def export_from_registry(mlflow_uri: str, model_name: str, stage: str):
    import mlflow.xgboost

    mlflow.set_tracking_uri(mlflow_uri)
    model_uri = f"models:/{model_name}/{stage}"
    print(f"Loading {model_uri} from MLflow ...")
    model = mlflow.xgboost.load_model(model_uri)
    MODEL_REPO_PATH.mkdir(parents=True, exist_ok=True)
    model.save_model(str(OUTPUT_PATH))
    print(f"Saved to {OUTPUT_PATH}")


def export_from_local(local_path: str):
    import xgboost as xgb

    model = xgb.XGBClassifier()
    model.load_model(local_path)
    MODEL_REPO_PATH.mkdir(parents=True, exist_ok=True)
    model.save_model(str(OUTPUT_PATH))
    print(f"Saved to {OUTPUT_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mlflow-uri", default="http://mlflow.mlflow.svc.cluster.local:80")
    parser.add_argument("--model-name", default="fraud-xgboost")
    parser.add_argument("--stage", default="Production")
    parser.add_argument("--local-model", default=None, help="Skip MLflow; load from local path")
    args = parser.parse_args()

    if args.local_model:
        export_from_local(args.local_model)
    else:
        export_from_registry(args.mlflow_uri, args.model_name, args.stage)

    print(f"Model size: {OUTPUT_PATH.stat().st_size / 1024:.1f} KB")

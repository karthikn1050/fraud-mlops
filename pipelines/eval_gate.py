"""Eval gate: challenger must beat champion by min-auc-delta on overall AUC
and must not drop recall on any high-risk segment by more than max-segment-recall-drop.

Exit 0 → promote challenger.  Exit 1 → keep champion.
"""
import argparse
import sys

import mlflow
from mlflow.tracking import MlflowClient


def get_champion_auc(client: MlflowClient, model_name: str) -> float:
    versions = client.get_latest_versions(model_name, stages=["Production"])
    if not versions:
        raise RuntimeError(f"No Production version found for model '{model_name}'")
    run_id = versions[0].run_id
    run = client.get_run(run_id)
    auc = run.data.metrics.get("auc") or run.data.metrics.get("val_auc")
    if auc is None:
        raise RuntimeError(
            f"Champion run {run_id} has no 'auc' or 'val_auc' metric"
        )
    return float(auc)


def get_challenger_metrics(client: MlflowClient, run_id: str) -> dict:
    run = client.get_run(run_id)
    metrics = run.data.metrics
    auc = metrics.get("auc") or metrics.get("val_auc")
    if auc is None:
        raise RuntimeError(
            f"Challenger run {run_id} has no 'auc' or 'val_auc' metric"
        )
    return {k: float(v) for k, v in metrics.items()} | {"auc": float(auc)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--champion-name", required=True)
    parser.add_argument("--challenger-run-id", required=True)
    parser.add_argument("--min-auc-delta", type=float, default=0.005)
    parser.add_argument("--max-segment-recall-drop", type=float, default=0.02)
    parser.add_argument(
        "--mlflow-tracking-uri",
        default=None,
        help="Defaults to MLFLOW_TRACKING_URI env var",
    )
    args = parser.parse_args()

    if args.mlflow_tracking_uri:
        mlflow.set_tracking_uri(args.mlflow_tracking_uri)

    client = MlflowClient()

    champion_auc = get_champion_auc(client, args.champion_name)
    challenger = get_challenger_metrics(client, args.challenger_run_id)
    challenger_auc = challenger["auc"]

    delta = challenger_auc - champion_auc
    print(f"Champion AUC : {champion_auc:.4f}")
    print(f"Challenger AUC: {challenger_auc:.4f}  (delta={delta:+.4f})")

    if delta < args.min_auc_delta:
        print(
            f"FAIL: challenger did not improve by {args.min_auc_delta} (got {delta:+.4f})",
            file=sys.stderr,
        )
        sys.exit(1)

    # Segment recall check — expect keys like recall_high_amount, recall_new_card, etc.
    segment_keys = [k for k in challenger if k.startswith("recall_")]
    champion_run = client.get_run(
        client.get_latest_versions(args.champion_name, stages=["Production"])[0].run_id
    )
    for key in segment_keys:
        champ_val = champion_run.data.metrics.get(key)
        if champ_val is None:
            continue
        drop = float(champ_val) - challenger[key]
        if drop > args.max_segment_recall_drop:
            print(
                f"FAIL: segment '{key}' recall dropped {drop:.4f} "
                f"(max allowed {args.max_segment_recall_drop})",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"  {key}: champion={champ_val:.4f}  challenger={challenger[key]:.4f}  drop={drop:+.4f}")

    print("PASS — challenger promoted")


if __name__ == "__main__":
    main()

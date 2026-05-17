"""Submit the KFP training pipeline and print the run_id to stdout.

Used by the nightly GitHub Actions workflow:
  RUN_ID=$(python pipelines/submit_pipeline.py --dataset-hash $HASH --git-sha $SHA)
  echo "run_id=$RUN_ID" >> $GITHUB_OUTPUT
"""
import argparse
import os
import sys

import kfp


KFP_ENDPOINT = os.getenv("KFP_ENDPOINT", "http://localhost:3000")
EXPERIMENT_NAME = os.getenv("KFP_EXPERIMENT", "fraud-nightly")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-hash", required=True)
    parser.add_argument("--git-sha", required=True)
    parser.add_argument("--pipeline-yaml", default="pipelines/training_pipeline.yaml")
    args = parser.parse_args()

    client = kfp.Client(host=KFP_ENDPOINT)

    # Ensure experiment exists
    try:
        experiment = client.get_experiment(experiment_name=EXPERIMENT_NAME)
    except Exception:
        experiment = client.create_experiment(EXPERIMENT_NAME)

    run = client.create_run_from_pipeline_package(
        pipeline_file=args.pipeline_yaml,
        arguments={
            "dataset_hash": args.dataset_hash,
            "git_sha": args.git_sha,
        },
        run_name=f"nightly-{args.git_sha[:8]}",
        experiment_name=EXPERIMENT_NAME,
    )

    run_id = run.run_id
    if not run_id:
        print("ERROR: no run_id returned from KFP", file=sys.stderr)
        sys.exit(1)

    # Wait for completion so the eval-gate job can query the metrics
    completed = client.wait_for_run_completion(run_id=run_id, timeout=7200)
    status = completed.run.status
    if status != "Succeeded":
        print(f"ERROR: pipeline run {run_id} ended with status '{status}'", file=sys.stderr)
        sys.exit(1)

    # Print bare run_id — captured by $(...) in the workflow
    print(run_id)


if __name__ == "__main__":
    main()

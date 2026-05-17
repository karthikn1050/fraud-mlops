"""
Airflow-wide OpenLineage configuration.

Set this env var (via Helm values or a Kubernetes Secret) on the Airflow
webserver, scheduler, and worker pods:

  AIRFLOW__OPENLINEAGE__TRANSPORT='{"type":"http","url":"http://marquez.lineage.svc.cluster.local:5000","endpoint":"api/v1/lineage"}'

The openlineage-airflow provider (installed automatically with
apache-airflow-providers-openlineage) registers a listener that fires
dataset-in / dataset-out events for every task without any DAG changes.

No code is needed here beyond documenting the contract:
  - namespace:  "fraud-airflow"
  - input naming:  "<dag_id>.<task_id>.input"
  - output naming: "<dag_id>.<task_id>.output"
  - model datasets emitted by the training DAG use the same names as
    the KFP components so Marquez can stitch the full lineage graph.
"""

MARQUEZ_URL = "http://marquez.lineage.svc.cluster.local:5000"
OPENLINEAGE_NAMESPACE = "fraud-airflow"

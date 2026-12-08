"""The data bucket name reaches the pods from SSM, never rebuilt from TARGET.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_object_storage_bucket_source.py

The storage stack names the bucket and publishes the name to SSM; the deploy
reads it from there, like every other CDK output. values.yaml.tpl used to
rebuild it as `fangorn-${TARGET}-data` — a second copy of the naming rule. Let
the two drift and every pod (Xylem, the Roots servers, MLflow) points at a bucket
that is not the environment's: S3 names are global, so it may well exist in
another account, and every read and write is a 403 that nothing at deploy time
notices.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_INFRA_DIR = Path(__file__).resolve().parents[2]
_VALUES_TPL = _INFRA_DIR / "helm" / "fangorn" / "values.yaml.tpl"
_DEPLOY_SCRIPT = _INFRA_DIR / "scripts" / "helm-deploy-fangorn.sh"
_SSM_PARAM = "/fangorn/${TARGET}/s3/data-bucket"


def _render(bucket: str) -> dict:
    text = _VALUES_TPL.read_text().replace("${S3_DATA_BUCKET}", bucket)
    return yaml.safe_load(re.sub(r"\$\{[A-Z0-9_]+\}", "x", text))


class TestBucketNameSource:
    def test_template_never_rebuilds_the_name_from_target(self) -> None:
        assert not re.search(r"fangorn-\$\{TARGET\}-data", _VALUES_TPL.read_text())

    def test_object_storage_uses_the_resolved_name(self) -> None:
        rendered = _render("fangorn-review1-data-fork")
        assert rendered["objectStorage"]["bucket"] == "fangorn-review1-data-fork"

    def test_mlflow_artifacts_use_the_resolved_name(self) -> None:
        rendered = _render("fangorn-review1-data-fork")
        env = rendered["mlops"]["mlflow"]["env"]
        assert env["MLFLOW_S3_ARTIFACT_ROOT"] == "s3://fangorn-review1-data-fork/mlflow"

    def test_deploy_reads_the_name_the_storage_stack_published(self) -> None:
        script = _DEPLOY_SCRIPT.read_text()
        assert f'export S3_DATA_BUCKET="$(get_ssm "{_SSM_PARAM}")"' in script

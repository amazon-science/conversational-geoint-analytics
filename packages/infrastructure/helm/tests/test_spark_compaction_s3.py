"""A site's S3 settings reach both of the compaction job's S3 clients.

A site on an S3-compatible store sets `objectStorage.endpoint`, and may set
`sparkCompaction.s3aCredentialsProvider`. The chart renders them into each
ScheduledSparkApplication's driver environment, and the job builds its Spark
session from that environment: the endpoint reaches Iceberg's S3FileIO and
Hadoop's S3A, which address buckets by path there, and the provider reaches S3A.
So this test feeds the rendered environment to the job itself.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from types import ModuleType

import pytest
from helm_test_helpers import INFRA_ROOT, helm_template_with_values

_JOB = INFRA_ROOT.parent / "services" / "spark-iceberg" / "jobs" / "iceberg_compact.py"
_ENDPOINT = "https://s3.store.example:9000"
_REGION = "us-east-1"
_PROVIDER = "org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider"
_S3_ENV = {"AWS_ENDPOINT_URL_S3", "S3A_CREDENTIALS_PROVIDER"}
_SITE = {
    "objectStorage": {"bucket": "lake", "region": _REGION, "endpoint": _ENDPOINT},
    "features": {"streaming": {"enabled": True}},
    "sparkCompaction": {
        "enabled": True,
        "tables": "ns.events",
        "catalogUri": "postgresql://xylem_user:secret@db:5432/fangorn",
        "s3aCredentialsProvider": _PROVIDER,
    },
}


@pytest.fixture(scope="module")
def job() -> Iterator[ModuleType]:
    """The job script, which is no package, loaded from its file."""
    spec = importlib.util.spec_from_file_location("iceberg_compact", _JOB)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


def _driver_env(values: dict) -> dict[str, dict[str, str]]:
    """Each ScheduledSparkApplication's driver envVars, by application name."""
    return {
        doc["metadata"]["name"]: doc["spec"]["template"]["driver"]["envVars"]
        for doc in helm_template_with_values(values)
        if doc["kind"] == "ScheduledSparkApplication"
    }


class TestSparkCompactionS3:
    def test_the_site_values_reach_both_s3_clients(
        self, job: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        apps = _driver_env(_SITE)
        assert set(apps) == {"fangorn-spark-compaction", "fangorn-spark-manifests"}

        for name, env in apps.items():
            for variable in _S3_ENV:
                monkeypatch.delenv(variable, raising=False)
            for variable, value in env.items():
                monkeypatch.setenv(variable, value)
            conf = job.spark_conf(job.IcebergCatalogConfig(), job.CompactionConfig())

            assert conf["spark.sql.catalog.fangorn.s3.endpoint"] == _ENDPOINT, name
            assert conf["spark.hadoop.fs.s3a.endpoint"] == _ENDPOINT, name
            assert conf["spark.sql.catalog.fangorn.s3.path-style-access"] == "true"
            assert conf["spark.hadoop.fs.s3a.path.style.access"] == "true", name
            assert conf["spark.hadoop.fs.s3a.endpoint.region"] == _REGION, name
            assert conf["spark.hadoop.fs.s3a.aws.credentials.provider"] == _PROVIDER

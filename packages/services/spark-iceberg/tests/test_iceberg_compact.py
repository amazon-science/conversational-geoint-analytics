"""The compaction job's Spark session takes its S3 access from its environment.

The job reaches S3 through two clients, Iceberg's S3FileIO and Hadoop's S3A.
AWS_ENDPOINT_URL_S3 reaches both, with path-style addressing, and S3A signs for
the Iceberg region there. S3A_CREDENTIALS_PROVIDER reaches S3A. With neither
set, the session talks to AWS S3 and S3A authenticates through the AWS SDK
default chain, the one S3FileIO uses, which reads a mounted AWS profile as well
as web identity, EKS Pod Identity and instance metadata.

Run with:
    uv run pytest packages/services/spark-iceberg/tests/
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

_JOB = Path(__file__).resolve().parents[1] / "jobs" / "iceberg_compact.py"
_CATALOG = "spark.sql.catalog.fangorn"
_S3A = "spark.hadoop.fs.s3a"
_JOB_ENV = {
    "ICEBERG_CATALOG_URI": "postgresql://xylem_user:secret@db:5432/fangorn",
    "ICEBERG_WAREHOUSE": "s3://bucket/xylem/iceberg",
    "ICEBERG_REGION": "us-east-1",
    "ICEBERG_TABLES": "ns.events",
}
_S3_ENV = ("AWS_ENDPOINT_URL_S3", "S3A_CREDENTIALS_PROVIDER")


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


@pytest.fixture
def session_conf(
    job: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., dict[str, str]]:
    """The Spark settings the job builds from its environment plus ``env``."""

    def build(**env: str) -> dict[str, str]:
        for name in _S3_ENV:
            monkeypatch.delenv(name, raising=False)
        for name, value in {**_JOB_ENV, **env}.items():
            monkeypatch.setenv(name, value)
        return job.spark_conf(job.IcebergCatalogConfig(), job.CompactionConfig())

    return build


class TestTheSessionsS3Access:
    def test_the_endpoint_reaches_both_clients(
        self, session_conf: Callable[..., dict[str, str]]
    ) -> None:
        conf = session_conf(AWS_ENDPOINT_URL_S3="http://minio.store:9000")

        assert conf[f"{_CATALOG}.s3.endpoint"] == "http://minio.store:9000"
        assert conf[f"{_CATALOG}.s3.path-style-access"] == "true"
        assert conf[f"{_S3A}.endpoint"] == "http://minio.store:9000"
        assert conf[f"{_S3A}.path.style.access"] == "true"
        assert conf[f"{_S3A}.endpoint.region"] == _JOB_ENV["ICEBERG_REGION"]

    def test_s3a_takes_the_configured_credentials_provider(
        self, session_conf: Callable[..., dict[str, str]]
    ) -> None:
        provider = "org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider"

        conf = session_conf(S3A_CREDENTIALS_PROVIDER=provider)

        assert conf[f"{_S3A}.aws.credentials.provider"] == provider

    def test_unset_means_aws_s3_through_the_sdk_default_chain(
        self, session_conf: Callable[..., dict[str, str]]
    ) -> None:
        conf = session_conf()

        assert not {
            f"{_CATALOG}.s3.endpoint",
            f"{_CATALOG}.s3.path-style-access",
            f"{_S3A}.endpoint",
            f"{_S3A}.endpoint.region",
            f"{_S3A}.path.style.access",
        } & set(conf)
        assert conf[f"{_S3A}.aws.credentials.provider"] == (
            "software.amazon.awssdk.auth.credentials.DefaultCredentialsProvider"
        )

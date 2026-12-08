"""The Spark compaction jobs run without the Spark web UI.

They are scheduled batch jobs, so nothing reads the driver's UI, and with it
off the driver's embedded Jetty server never listens.
"""

import pytest
from helm_test_helpers import helm_template_with_values

_SPARK_KINDS = {"SparkApplication", "ScheduledSparkApplication"}


@pytest.fixture(scope="module")
def spark_apps() -> list[dict]:
    manifests = helm_template_with_values({
        "objectStorage": {"bucket": "test-bucket", "region": "us-east-1"},
        "features": {"streaming": {"enabled": True}},
        "sparkCompaction": {"enabled": True},
    })
    return [doc for doc in manifests if doc.get("kind") in _SPARK_KINDS]


class TestSparkCompactionUi:
    def test_compaction_jobs_render(self, spark_apps: list[dict]) -> None:
        assert spark_apps

    def test_every_job_disables_the_spark_ui(self, spark_apps: list[dict]) -> None:
        for app in spark_apps:
            spec = app["spec"].get("template", app["spec"])
            assert spec["sparkConf"].get("spark.ui.enabled") == "false", app[
                "metadata"
            ]["name"]

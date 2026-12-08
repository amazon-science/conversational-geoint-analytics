"""An unset objectStorage.region renders no AWS region variable.

The SDKs read AWS_DEFAULT_REGION and AWS_REGION before the region in the AWS
profile, and an empty value counts as set: a pod given an empty one resolves
region '', so a site's mounted AWS config (the credential_process recipe in
docs/deployment/configuration-reference.md) never supplies its region. With the
region unset the chart renders neither variable; with it set, every reader
gets it.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest
import yaml
from helm_test_helpers import CHART_PATH, COMPONENTS_FILE, deep_merge, render_local_env
from render_invariants import pod_containers, pod_specs, render

_REGION_VARIABLES = {"AWS_DEFAULT_REGION", "AWS_REGION"}

# Every workload on, Spark included, whose driver and executor take the region
# through the CRD's envVars map rather than a container env list.
_ALL_WORKLOADS = {
    "features": {"mlops": {"enabled": True}, "streaming": {"enabled": True}},
    "mlops": {"enabled": True},
    "sparkCompaction": {"enabled": True, "tables": "db.t"},
    "objectStorage": {"region": ""},
}


def _region_values(docs: list[dict]) -> dict[str, str]:
    """`<owner>:<container or role>:<variable>` -> value, for every region
    variable a render sets."""
    found = {}
    for owner, spec in pod_specs(docs):
        for container in pod_containers(spec):
            for entry in container.get("env") or []:
                if entry["name"] in _REGION_VARIABLES and "value" in entry:
                    found[f"{owner}:{container['name']}:{entry['name']}"] = entry[
                        "value"
                    ]
    for doc in docs:
        if doc["kind"] == "ScheduledSparkApplication":
            for role in ("driver", "executor"):
                env_vars = doc["spec"]["template"][role].get("envVars") or {}
                for name in _REGION_VARIABLES & set(env_vars):
                    found[f"{doc['metadata']['name']}:{role}:{name}"] = env_vars[name]
    return found


def _values_file(values: dict) -> Path:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
        yaml.safe_dump(values, handle)
    return Path(handle.name)


# Every region reader on, for a plain helm install: the MLOps plane and the
# Roots servers that are off by default.
_READERS_ON = {
    "features": {"mlops": {"enabled": True}},
    "mlops": {"enabled": True},
    "components": {"roots-geospatial-location": {"enabled": True}},
    "objectStorage": {"bucket": "bucket"},
    "global": {"imageRegistry": "registry.example.com/fangorn-site"},
}


class TestTheRegionVariables:
    @pytest.mark.parametrize("iam_auth", [False, True])
    def test_an_unset_region_renders_none(self, iam_auth: bool) -> None:
        """With IAM database auth too, whose env and db-init's bootstrap
        container fall back from database.region to objectStorage.region."""
        scenario = deep_merge(_ALL_WORKLOADS, {"database": {"iamAuth": iam_auth}})
        found = _region_values(render_local_env(scenario))
        assert not {key for key, value in found.items() if not value}, found

    @pytest.mark.parametrize("region", ["us-gov-west-1"])
    def test_a_set_region_reaches_xylem_the_roots_servers_and_spark(
        self, region: str
    ) -> None:
        docs = render_local_env(
            deep_merge(_ALL_WORKLOADS, {"objectStorage": {"region": region}})
        )
        found = _region_values(docs)
        readers = {key.split(":")[0] for key, value in found.items() if value == region}
        assert "Deployment/fangorn-xylem" in readers
        assert any(r.startswith("Deployment/fangorn-roots-") for r in readers)
        assert "fangorn-spark-compaction" in readers


_RECIPE_DOC = (
    Path(__file__).resolve().parents[4] / "docs/deployment/configuration-reference.md"
)
_RECIPE_HEADING = "### Using `credential_process` for AWS credentials"

# The services whose config requires a region, from AWS_DEFAULT_REGION.
_REGION_READERS = {
    "entmoot",
    "entmoot-worker",
    "roots-mlops-training",
    "roots-text-documents",
    "roots-geospatial-location",
}


def _recipe_values() -> dict:
    """The values the credential_process recipe on the page gives."""
    text = _RECIPE_DOC.read_text()
    section = text[text.index(_RECIPE_HEADING) :].split("\n## ")[0]
    block = re.search(r"```yaml\n(.*?)```", section, re.S)
    assert block, f"the recipe in {_RECIPE_DOC.name} changed shape"
    return yaml.safe_load(block.group(1))


class TestTheCredentialProcessRecipe:
    def test_every_region_reader_gets_a_region(self) -> None:
        """The recipe's values, on a plain helm install with every reader on."""
        docs = render(
            CHART_PATH,
            [
                COMPONENTS_FILE,
                _values_file(_recipe_values()),
                _values_file(_READERS_ON),
            ],
        )
        found = _region_values(docs)
        assert not {key for key, value in found.items() if not value}, found
        containers = {
            key.split(":")[1]
            for key, value in found.items()
            if value and "AWS_DEFAULT_REGION" in key
        }
        assert _REGION_READERS <= containers, _REGION_READERS - containers

"""FANGORN_RELEASE: the commit a deploy came from, on Fangorn's own containers.

helm-deploy-fangorn.sh sets `global.release`. Every container that runs
Fangorn's code gets it as FANGORN_RELEASE: roots-mlops-training copies it onto the
training Jobs and predictors it creates, and heartwood's tracing reports it as
`service.version`. Third-party servers and the db-init and reaper Jobs'
containers don't get it, since nothing in them reads it. Unset, it renders
nowhere.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import deep_merge, render_aws_env, render_local_env
from render_invariants import pod_containers, pod_specs

# All digits, as a short SHA can be: the env value must still be a string.
RELEASE = "1234567"

# Everything optional switched on, so every pod-bearing template renders.
_ALL_WORKLOADS = {
    "features": {"mlops": {"enabled": True}, "streaming": {"enabled": True}},
    "mlops": {"enabled": True},
    "sparkCompaction": {"enabled": True, "tables": "db.t"},
    # The fangorn chart runs no Valkey: it points at the fangorn-data chart's.
    "valkey": {"mode": "off", "url": "redis://fangorn-data-valkey:6379"},
    "litellm": {"enabled": True, "config": "model_list: []"},
    "ollama": {"enabled": True},
}

# Containers that run no Fangorn code that reads the release.
_WITHOUT_RELEASE = {
    "copy-dbmate",
    "copy-node-modules",
    "create-secrets",
    "db-iam-bootstrap",
    "db-upgrade",
    "init",
    "litellm",
    "mlflow",
    "ollama",
    "reaper",
    "wait-for-postgres",
}


def _render(scenario: str, overrides: dict) -> list[dict]:
    values = deep_merge(_ALL_WORKLOADS, overrides)
    if scenario == "aws":
        return render_aws_env(
            "review", overrides=deep_merge(values, {"database": {"iamAuth": True}})
        )
    return render_local_env(values)


def _release_by_container(docs: list[dict]) -> dict[str, list]:
    """`<owner>:<container>` → the FANGORN_RELEASE entries it lists."""
    return {
        f"{owner}:{container['name']}": [
            entry
            for entry in container.get("env") or []
            if entry["name"] == "FANGORN_RELEASE"
        ]
        for owner, spec in pod_specs(docs)
        for container in pod_containers(spec)
    }


@pytest.mark.parametrize("scenario", ["aws", "local"])
class TestTheRelease:
    def test_every_fangorn_container_gets_it_and_no_other(self, scenario: str) -> None:
        found = _release_by_container(
            _render(scenario, {"global": {"release": RELEASE}})
        )
        expected = {
            name: (
                []
                if name.split(":")[1] in _WITHOUT_RELEASE
                else [{"name": "FANGORN_RELEASE", "value": RELEASE}]
            )
            for name in found
        }
        assert found == expected
        assert any(found.values())

    def test_unset_it_renders_nowhere(self, scenario: str) -> None:
        found = _release_by_container(_render(scenario, {}))
        assert not any(found.values()), sorted(k for k, v in found.items() if v)

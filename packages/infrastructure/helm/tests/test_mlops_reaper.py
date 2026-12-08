"""The mlops reapers never delete a capability's endpoint or its pods.

Only roots-mlops-capabilities knows which InferenceServices capabilities use, so its
endpoint reaper deletes the unused ones and the CronJob reaps none. The CronJob
takes the reaper ages from ``mlops.reaper`` and so does roots-mlops-capabilities.

The CronJob's orphan-pod phase leaves out every InferenceService's pods.
Deleting one frees nothing, since its ReplicaSet recreates it, and it restarts a
live predictor.

``mlops.reaper.enabled: false`` turns the CronJob off, as it does the endpoint
reaper.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import render_local_env

_NOT_AN_ENDPOINT_POD = "-l '!serving.kserve.io/inferenceservice'"


def _named(docs: list[dict], kind: str, suffix: str) -> dict:
    (doc,) = [
        d
        for d in docs
        if d.get("kind") == kind and d["metadata"]["name"].endswith(suffix)
    ]
    return doc


def _reaper_script(docs: list[dict]) -> str:
    cron = _named(docs, "CronJob", "mlops-reaper")
    (container,) = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    return container["args"][0]


def _phase(script: str, number: int) -> str:
    return script.split(f"# --- Phase {number}:")[1].split("# --- Phase")[0]


def _capabilities_env(docs: list[dict]) -> dict[str, str]:
    deployment = _named(docs, "Deployment", "roots-mlops-capabilities")
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value") for e in container["env"]}


class TestEndpointsAreReapedOnlyWhereCapabilitiesAreKnown:
    def test_the_cronjob_cannot_reach_an_inference_service(self):
        docs = render_local_env()

        role = _named(docs, "Role", "mlops-reaper")

        assert "inferenceservices" not in _reaper_script(docs)
        assert not [r for r in role["rules"] if "inferenceservices" in r["resources"]]

    @pytest.mark.parametrize(
        ("reaper", "expected"),
        [
            (
                {},
                {"ENABLED": "true", "UNHEALTHY_AFTER_MINUTES": "5"},
            ),
            (
                {"enabled": False, "pendingThresholdMinutes": 45},
                {"ENABLED": "false", "UNHEALTHY_AFTER_MINUTES": "45"},
            ),
        ],
        ids=["local-defaults", "overridden"],
    )
    def test_roots_capabilities_takes_the_reaper_values(
        self, reaper: dict, expected: dict[str, str]
    ):
        docs = render_local_env({"mlops": {"reaper": reaper}} if reaper else None)

        env = _capabilities_env(docs)

        assert {
            key: env[f"ROOTS_CAPABILITIES_REAPER_{key}"] for key in expected
        } == expected
        assert env["ROOTS_CAPABILITIES_REAPER_UNUSED_AFTER_HOURS"] == "24"


class TestEndpointPodsAreNeverReaped:
    def test_the_orphan_pod_phase_lists_no_endpoint_pods(self):
        pod_listing = next(
            line
            for line in _phase(_reaper_script(render_local_env()), 2).splitlines()
            if "kubectl get pods" in line and line.lstrip().startswith("for ")
        )

        listings = pod_listing.split("kubectl get pods")[1:]

        assert len(listings) == 2
        for listing in listings:
            assert _NOT_AN_ENDPOINT_POD in listing.split("-o jsonpath")[0]


class TestTheReaperSwitch:
    def test_the_cronjob_runs_unless_turned_off(self) -> None:
        docs = render_local_env()

        assert _named(docs, "CronJob", "mlops-reaper")

    def test_enabled_false_renders_no_reaper(self) -> None:
        docs = render_local_env({"mlops": {"reaper": {"enabled": False}}})

        assert not [d for d in docs if d["metadata"]["name"].endswith("mlops-reaper")]

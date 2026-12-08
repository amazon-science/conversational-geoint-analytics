"""Render tests: the deployed UI reads its test-seed secret from a Secret.

``/api/auth/test-seed`` mints admin sessions, gated on ``TEST_SEED_SECRET``. In
the AWS overlays that enable it (review, integ) the value must come from the
``fangorn-test-seed-secret`` Secret, which an ExternalSecret projects from the
CDK-generated Secrets Manager entry, never from a literal in the Deployment
spec. CI reads the same Secret to send it.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import AWS_ENV_VALUES_FILES, render_aws_env


def _ui_env(manifests: list[dict]) -> list[dict]:
    (deployment,) = [
        doc
        for doc in manifests
        if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "fangorn-ui"
    ]
    containers = deployment["spec"]["template"]["spec"]["containers"]
    (ui,) = [c for c in containers if c["name"] == "ui"]
    return ui["env"]


@pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
def test_the_ui_reads_the_test_seed_secret_from_its_secret(env_name: str) -> None:
    entries = [
        e for e in _ui_env(render_aws_env(env_name)) if e["name"] == "TEST_SEED_SECRET"
    ]

    assert entries == [
        {
            "name": "TEST_SEED_SECRET",
            "valueFrom": {
                "secretKeyRef": {
                    "name": "fangorn-test-seed-secret",
                    "key": "TEST_SEED_SECRET",
                }
            },
        }
    ]

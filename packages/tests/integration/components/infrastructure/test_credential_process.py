"""The documented credential_process recipe works in the cluster.

docs/deployment/configuration-reference.md tells an operator to mount an AWS
config naming a helper script through `global.extraVolumes`,
`global.extraVolumeMounts` and `global.extraEnv`. This runs that recipe, read
from the page itself, in a short-lived pod: the platform's own Python image,
security context and ServiceAccount (so EKS Pod Identity is injected too), and
a helper that prints fixed fake credentials. boto3 and DuckDB's
`credential_chain` (Xylem's S3 reader) both resolving them proves the mount, the
executable bit, the image's shell and the provider order the page describes. No
AWS call is made: resolving credentials only runs the helper.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import PurePosixPath

import pytest
import yaml
from fixtures._cluster import kubectl_json, run
from fixtures.components import REPO_ROOT

pytestmark = pytest.mark.component

PLATFORM_NAMESPACE = os.getenv("FANGORN_PLATFORM_NAMESPACE", "fangorn-platform")
IMAGE_SOURCE = "fangorn-xylem"
RECIPE_DOC = REPO_ROOT / "docs/deployment/configuration-reference.md"
RECIPE_HEADING = "### Using `credential_process` for AWS credentials"
FAKE_ACCESS_KEY = "FANGORN-FAKE-ACCESS-KEY"
PROBE = """
import boto3, duckdb
from fangorn.heartwood.duckdb.extensions import extension_connect_config

credentials = boto3.Session().get_credentials()
con = duckdb.connect(config=extension_connect_config())
for extension in ("httpfs", "aws"):
    con.load_extension(extension)
con.sql("CREATE SECRET probe (TYPE s3, PROVIDER credential_chain)")
(secret,) = con.sql(
    "SELECT secret_string FROM duckdb_secrets() WHERE name = 'probe'"
).fetchone()
duckdb_key = dict(f.split("=", 1) for f in secret.split(";") if "=" in f)["key_id"]
print(credentials.method, credentials.access_key, duckdb_key)
"""
POD_DEADLINE_SECONDS = 240


def _recipe() -> tuple[str, dict]:
    """The AWS config file and the `global` pod settings the page documents."""
    text = RECIPE_DOC.read_text()
    section = text[text.index(RECIPE_HEADING) + len(RECIPE_HEADING) :]
    section = re.split(r"\n#{2,3} ", section, maxsplit=1)[0]
    config = re.search(r"cat > config <<'EOF'\n(.*?)\nEOF", section, re.S)
    values = re.search(r"```yaml\n(.*?)```", section, re.S)
    assert config and values, f"the recipe in {RECIPE_DOC.name} changed shape"
    return config.group(1) + "\n", yaml.safe_load(values.group(1))["global"]


def _helper_script() -> str:
    credentials = {
        "Version": 1,
        "AccessKeyId": FAKE_ACCESS_KEY,
        "SecretAccessKey": "fangorn-fake-secret",  # pragma: allowlist secret
        "SessionToken": "fangorn-fake-session-token",
        "Expiration": "2099-01-01T00:00:00Z",
    }
    return f"#!/bin/sh\nprintf '%s\\n' '{json.dumps(credentials)}'\n"


def _probe_objects(name: str) -> list[dict]:
    aws_config, settings = _recipe()
    helper = re.search(r"credential_process\s*=\s*(\S+)", aws_config)
    assert helper, "the documented AWS config names no credential_process"
    helper_path = PurePosixPath(helper.group(1))
    (volume,) = settings["extraVolumes"]
    (mount,) = settings["extraVolumeMounts"]
    assert helper_path.parent == PurePosixPath(mount["mountPath"]), (
        f"credential_process {helper_path} is not in the mounted {mount['mountPath']}"
    )
    volume = {**volume, "configMap": {**volume["configMap"], "name": name}}

    source = kubectl_json("get", "deployment", IMAGE_SOURCE, "-n", PLATFORM_NAMESPACE)
    pod_spec = source["spec"]["template"]["spec"]
    container = pod_spec["containers"][0]
    spec = {
        "restartPolicy": "Never",
        "activeDeadlineSeconds": POD_DEADLINE_SECONDS,
        "serviceAccountName": pod_spec.get("serviceAccountName", "default"),
        "volumes": [volume],
        "containers": [
            {
                "name": "probe",
                "image": container["image"],
                "imagePullPolicy": "IfNotPresent",
                "command": ["python", "-c", PROBE],
                "env": settings["extraEnv"],
                "volumeMounts": [mount],
                "resources": {
                    "requests": {"cpu": "100m", "memory": "256Mi"},
                    "limits": {"cpu": "100m", "memory": "256Mi"},
                },
            }
        ],
    }
    for key in ("securityContext", "imagePullSecrets", "nodeSelector", "tolerations"):
        if pod_spec.get(key):
            spec[key] = pod_spec[key]
    if container.get("securityContext"):
        spec["containers"][0]["securityContext"] = container["securityContext"]
    metadata = {
        "name": name,
        "namespace": PLATFORM_NAMESPACE,
        "labels": {"app.kubernetes.io/name": "credential-process-probe"},
    }
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": metadata,
            "data": {"config": aws_config, helper_path.name: _helper_script()},
        },
        {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": spec},
    ]


@pytest.fixture
def probe_pod() -> Iterator[str]:
    name = f"credential-process-probe-{uuid.uuid4().hex[:8]}"
    objects = {"apiVersion": "v1", "kind": "List", "items": _probe_objects(name)}
    try:
        run("kubectl", "create", "-f", "-", stdin=json.dumps(objects))
        yield name
    finally:
        run(
            "kubectl",
            "delete",
            "pod,configmap",
            name,
            "-n",
            PLATFORM_NAMESPACE,
            "--ignore-not-found",
            "--wait=false",
        )


def _finished_phase(name: str) -> str:
    deadline = time.monotonic() + POD_DEADLINE_SECONDS
    while True:
        pod = kubectl_json("get", "pod", name, "-n", PLATFORM_NAMESPACE)
        phase = pod["status"].get("phase", "Pending")
        if phase in ("Succeeded", "Failed"):
            return phase
        if time.monotonic() > deadline:
            statuses = pod["status"].get("containerStatuses") or pod["status"]
            pytest.fail(
                f"{name} still {phase} after {POD_DEADLINE_SECONDS}s: {statuses}"
            )
        time.sleep(3)


class TestCredentialProcessRecipe:
    @pytest.mark.timeout(POD_DEADLINE_SECONDS + 60)
    def test_boto3_and_duckdb_resolve_credentials_through_the_helper(
        self, probe_pod: str
    ) -> None:
        phase = _finished_phase(probe_pod)
        logs = run("kubectl", "logs", probe_pod, "-n", PLATFORM_NAMESPACE).strip()
        assert phase == "Succeeded", f"the probe pod {phase}: {logs}"
        assert logs == f"custom-process {FAKE_ACCESS_KEY} {FAKE_ACCESS_KEY}", logs

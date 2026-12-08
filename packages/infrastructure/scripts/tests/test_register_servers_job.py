"""The register-servers Job manifest and its Makefile envsubst allow-list must
agree, and its image must be overridable for air-gapped clusters.

``make register-servers-job`` renders ``register-servers-job.yaml`` with
``envsubst '$REGISTER_JOB_NAMESPACE $REGISTER_JOB_IMAGE $KEYCLOAK_GRANT_TYPE'``
and pipes it to ``kubectl apply``. envsubst substitutes only the vars in that
allow-list, so a ``${VAR}`` in the manifest that is not listed ships an
unsubstituted literal straight into the cluster. And the default image is an
unqualified docker.io ref, so ``REGISTER_JOB_IMAGE`` must stay an overridable
placeholder — the air-gap path this Job exists for cannot pull it otherwise.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
from pathlib import Path

import yaml

_MANIFEST = Path(__file__).resolve().parents[1] / "register-servers-job.yaml"
_MAKEFILE = Path(__file__).resolve().parents[4] / "Makefile"


def _manifest_placeholders() -> set[str]:
    return set(re.findall(r"\$\{([A-Z0-9_]+)\}", _MANIFEST.read_text()))


def _allow_list() -> set[str]:
    match = re.search(
        r"envsubst\s+'([^']*)'\s*\\?\s*\n\s*<[^\n]*register-servers-job\.yaml",
        _MAKEFILE.read_text(),
    )
    assert match, "no register-servers-job envsubst call found in the Makefile"
    return set(re.findall(r"\$([A-Z0-9_]+)", match.group(1)))


def test_every_manifest_placeholder_is_in_the_allow_list() -> None:
    missing = _manifest_placeholders() - _allow_list()
    assert not missing, (
        f"{sorted(missing)} appear as ${{...}} in register-servers-job.yaml but are "
        f"absent from the Makefile envsubst allow-list — they ship unsubstituted "
        f"to kubectl apply"
    )


def test_no_unsubstituted_placeholder_remains_after_render() -> None:
    text = _MANIFEST.read_text()
    for var in _allow_list():
        text = text.replace(f"${{{var}}}", "value")
    assert "${" not in text, "an unsubstituted ${...} remains after the allow-list"


def test_image_is_overridable() -> None:
    assert "REGISTER_JOB_IMAGE" in _manifest_placeholders(), (
        "the image is hardcoded — an air-gapped cluster cannot point it at a mirror"
    )
    assert "REGISTER_JOB_IMAGE" in _allow_list()


def _render(**env: str) -> list[dict]:
    out = subprocess.run(  # nosec B603 B607
        ["envsubst", " ".join(f"${v}" for v in sorted(_allow_list()))],
        input=_MANIFEST.read_text(),
        capture_output=True,
        text=True,
        check=True,
        env={
            "PATH": os.environ["PATH"],
            "REGISTER_JOB_NAMESPACE": "fangorn-platform",
            "REGISTER_JOB_IMAGE": "registry.example.com/fangorn-acme/alpine/kubectl:1",
            "KEYCLOAK_GRANT_TYPE": "password",
            "REGISTER_JOB_PULL_SECRETS": "[]",
            **env,
        },
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _job_pod(docs: list[dict]) -> dict:
    job = next(d for d in docs if d["kind"] == "Job")
    return job["spec"]["template"]["spec"]


def test_the_job_pod_takes_the_registry_pull_secrets() -> None:
    pod = _job_pod(_render(REGISTER_JOB_PULL_SECRETS="[{name: registry-pull}]"))
    assert pod["imagePullSecrets"] == [{"name": "registry-pull"}]


def test_with_no_pull_secret_the_job_pod_names_none() -> None:
    assert _job_pod(_render())["imagePullSecrets"] == []

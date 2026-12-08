"""helm-deploy-fangorn.sh moves a release off a repeated env name.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_helm_deploy_env_transition.py

A strategic-merge patch that takes an env name from two entries to one deletes
every entry with that name, so a plain upgrade leaves the pod without it. When
the deployed release repeats a name, the deploy runs one upgrade without
``--wait`` (which drops it) before the normal one (which adds it back). helm and
kubectl are stubbed on PATH, yq is real; the deploy runs in MODE=local. After
the waited upgrade the deploy checks every live workload still carries each env
name the release renders.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._fake_kubectl import (
    install_fake_kubectl,
)

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "helm-deploy-fangorn.sh"

_HELM_STUB = """#!/usr/bin/env bash
echo "$*" >> "$HELM_LOG"
if [[ "$1 $2" == "get manifest" ]]; then
    printf '%s' "$RELEASE_MANIFEST"
fi
exit 0
"""

# Runs after the local-k3s guard's reads, which _fake_kubectl answers.
_KUBECTL_FALLTHROUGH = """if [[ "$1 $2" == "get -f" ]]; then
    requested=$(cat)
    printf '%s' "${LIVE_MANIFEST-$requested}"
fi
exit 0
"""


def _deployment(*env_names: str) -> str:
    env = "".join(
        f"            - name: {name}\n              value: v\n" for name in env_names
    )
    return (
        "kind: Deployment\n"
        "metadata:\n  name: fangorn-roots-geospatial-stac\n"
        "spec:\n  template:\n    spec:\n      containers:\n"
        "        - name: stac\n          env:\n" + env
    )


def _cronjob(*env_names: str) -> str:
    env = "".join(
        f"                    - name: {name}\n                      value: v\n"
        for name in env_names
    )
    return (
        "kind: CronJob\n"
        "metadata:\n  name: fangorn-reaper\n"
        "spec:\n  jobTemplate:\n    spec:\n      template:\n        spec:\n"
        "          initContainers:\n"
        "            - name: wait\n              env:\n" + env
    )


def _deploy(
    tmp_path: Path,
    release_manifest: str,
    *,
    yq: str | None = None,
    live_manifest: str | None = None,
) -> tuple[subprocess.CompletedProcess, Path]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir, fallthrough=_KUBECTL_FALLTHROUGH)
    stubs = [("helm", _HELM_STUB)]
    if yq is not None:
        stubs.append(("yq", yq))
    for name, body in stubs:
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    helm_log = tmp_path / "helm.log"
    helm_log.touch()
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        cwd=str(_INFRA),
        timeout=60,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
            "MODE": "local",
            "S3_BUCKET": "fangorn-test-bucket",
            "FANGORN_SKIP_CONFIG": "true",
            "FANGORN_CERTS_MANIFEST": str(tmp_path / "absent.yaml"),
            "HELM_LOG": str(helm_log),
            "RELEASE_MANIFEST": release_manifest,
            **({} if live_manifest is None else {"LIVE_MANIFEST": live_manifest}),
        },
        check=False,
    )
    return result, helm_log


def _upgrades(tmp_path: Path, release_manifest: str) -> list[str]:
    result, helm_log = _deploy(tmp_path, release_manifest)
    assert result.returncode == 0, result.stderr
    return [
        line for line in helm_log.read_text().splitlines() if line.startswith("upgrade")
    ]


class TestAReleaseThatRepeatsAnEnvName:
    def test_gets_an_unwaited_upgrade_before_the_waited_one(self, tmp_path):
        upgrades = _upgrades(
            tmp_path,
            _deployment(
                "ROOTS_STAC_WARDEN_URL", "OTEL_SERVICE_NAME", "ROOTS_STAC_WARDEN_URL"
            ),
        )

        assert len(upgrades) == 2
        assert "--wait" not in upgrades[0].split()
        assert "--wait" in upgrades[1].split()

    def test_in_a_cronjob_init_container_is_found_too(self, tmp_path):
        upgrades = _upgrades(tmp_path, _cronjob("WARDEN_URL", "WARDEN_URL"))

        assert len(upgrades) == 2


class TestAReleaseWithUniqueEnvNames:
    def test_gets_one_waited_upgrade(self, tmp_path):
        upgrades = _upgrades(
            tmp_path,
            _deployment("ROOTS_STAC_WARDEN_URL", "OTEL_SERVICE_NAME")
            + "---\n"
            + _deployment("OTEL_SERVICE_NAME"),
        )

        assert len(upgrades) == 1
        assert "--wait" in upgrades[0].split()

    def test_on_a_fresh_install_gets_one_waited_upgrade(self, tmp_path):
        upgrades = _upgrades(tmp_path, "")

        assert len(upgrades) == 1
        assert "--wait" in upgrades[0].split()


class TestWithoutMikefarahYq:
    def test_the_deploy_refuses_before_any_upgrade(self, tmp_path):
        result, helm_log = _deploy(
            tmp_path,
            _deployment("ROOTS_STAC_WARDEN_URL", "ROOTS_STAC_WARDEN_URL"),
            yq="#!/usr/bin/env bash\necho 'yq 3.4.3'\n",
        )

        assert result.returncode != 0
        assert "yq (mikefarah v4) is required" in result.stderr
        assert "upgrade" not in helm_log.read_text()


class TestALiveWorkloadMissingARenderedEnvName:
    def test_fails_the_deploy_and_names_it(self, tmp_path):
        result, _ = _deploy(
            tmp_path,
            _deployment("ROOTS_STAC_WARDEN_URL", "OTEL_SERVICE_NAME"),
            live_manifest=_deployment("OTEL_SERVICE_NAME"),
        )

        assert result.returncode != 0
        assert (
            "Deployment/fangorn-platform/fangorn-roots-geospatial-stac stac ROOTS_STAC_WARDEN_URL"
            in result.stderr
        )

    def test_in_a_cronjob_init_container_fails_the_deploy(self, tmp_path):
        result, _ = _deploy(
            tmp_path,
            _cronjob("WARDEN_URL", "OTEL_SERVICE_NAME"),
            live_manifest=_cronjob("OTEL_SERVICE_NAME"),
        )

        assert result.returncode != 0
        assert "fangorn-reaper wait WARDEN_URL" in result.stderr

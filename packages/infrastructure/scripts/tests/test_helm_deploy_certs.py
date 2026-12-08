"""Tests for the cert-materialization branch in helm-deploy-fangorn.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

What this pins: the block that runs materialize-certs.sh before `helm upgrade`.
It carries four decisions that regress silently — the manifest path derived from
``${TARGET}``, the ``FANGORN_CERTS_MANIFEST`` / ``FANGORN_CERTS_DIR`` overrides,
``certs/`` defaulted from the manifest's directory, and the no-op when no
manifest exists — plus an ordering constraint (must run before helm mounts the
secret) and the material gate that makes a credential-less redeploy verify the
declared secrets exist instead of aborting the whole platform deploy. A rename
of the ``<target>-certs.yaml`` convention or a lost ordering makes the connector
start against a stale or absent secret, which is the failure class the feature
closes; its two sibling scripts each already have a dedicated test.

The deploy runs in MODE=local with helm/kubectl stubbed on PATH and
materialize-certs.sh replaced via FANGORN_MATERIALIZE_CERTS with a recorder, so
the test is offline and asserts only the decision, not a real deploy.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "helm-deploy-fangorn.sh"

_HELM_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$HELM_ARGS"
echo "helm-$1" >> "$ORDER_LOG"
exit 0
"""

_MATERIALIZE_RECORDER = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$MATERIALIZE_LOG"
echo materialize >> "$ORDER_LOG"
exit "${RECORDER_EXIT:-0}"
"""


class _Deploy:
    """One MODE=local run of helm-deploy-fangorn.sh with the cert step stubbed."""

    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        bindir = tmp_path / "bin"
        bindir.mkdir()
        (bindir / "helm").write_text(_HELM_STUB)
        # Impersonates a local k3s, so MODE=local passes the k3s guard.
        install_fake_kubectl(bindir)
        self.recorder = bindir / "materialize-recorder.sh"
        self.recorder.write_text(_MATERIALIZE_RECORDER)
        (bindir / "helm").chmod(0o755)
        self.recorder.chmod(0o755)
        self.helm_args = tmp_path / "helm-args.txt"
        self.materialize_log = tmp_path / "materialize.log"
        self.order_log = tmp_path / "order.log"
        self._bindir = bindir

    def run(self, **env_overrides: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self._bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
            "MODE": "local",
            "S3_BUCKET": "fangorn-test-bucket",
            "FANGORN_SKIP_CONFIG": "true",
            "FANGORN_MATERIALIZE_CERTS": str(self.recorder),
            "HELM_ARGS": str(self.helm_args),
            "MATERIALIZE_LOG": str(self.materialize_log),
            "ORDER_LOG": str(self.order_log),
        }
        env.update(env_overrides)
        return subprocess.run(  # nosec B607
            ["bash", str(_SCRIPT)],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(_INFRA),
            timeout=60,
        )

    def materialize_argv(self) -> str:
        return self.materialize_log.read_text() if self.materialize_log.exists() else ""

    def order(self) -> list[str]:
        return self.order_log.read_text().split() if self.order_log.exists() else []

    def helm_ran_upgrade(self) -> bool:
        return self.helm_args.exists() and "upgrade" in self.helm_args.read_text()


class TestManifestResolution:
    def test_no_op_when_manifest_absent(self, tmp_path):
        d = _Deploy(tmp_path)
        result = d.run(
            FANGORN_CERTS_MANIFEST=str(tmp_path / "does-not-exist.yaml"),
        )
        assert result.returncode == 0, result.stderr
        assert d.materialize_argv() == ""
        assert d.helm_ran_upgrade()

    def test_manifest_and_dir_overrides_are_used(self, tmp_path):
        manifest = tmp_path / "custom-certs.yaml"
        manifest.write_text("caBundle:\n  secretName: x\n  file: ca.pem\n")
        certs_dir = tmp_path / "mycerts"
        certs_dir.mkdir()
        d = _Deploy(tmp_path)
        result = d.run(
            FANGORN_CERTS_MANIFEST=str(manifest),
            FANGORN_CERTS_DIR=str(certs_dir),
        )
        assert result.returncode == 0, result.stderr
        argv = d.materialize_argv()
        assert f"--manifest\n{manifest}" in argv
        assert f"--certs-dir\n{certs_dir}" in argv
        assert "--verify-only" not in argv

    def test_certs_dir_defaults_to_manifest_sibling(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        manifest = sub / "custom-certs.yaml"
        manifest.write_text("caBundle:\n  secretName: x\n  file: ca.pem\n")
        (sub / "certs").mkdir()
        d = _Deploy(tmp_path)
        result = d.run(FANGORN_CERTS_MANIFEST=str(manifest))
        assert result.returncode == 0, result.stderr
        assert f"--certs-dir\n{sub / 'certs'}" in d.materialize_argv()

    def _scaffold(self, tmp_path, filename: str) -> tuple[Path, Path]:
        """A throwaway INFRA_DIR with one config/deployments/<filename>, never
        the tracked source tree (a killed run leaves nothing behind, and it can't
        be materialized by a real deploy)."""
        infra = tmp_path / "infra"
        (infra / "config" / "deployments").mkdir(parents=True)
        manifest = infra / "config" / "deployments" / filename
        manifest.write_text("caBundle:\n  secretName: x\n  file: ca.pem\n")
        certs_dir = tmp_path / "certs"
        certs_dir.mkdir()
        return infra, manifest

    def test_manifest_path_derived_from_target(self, tmp_path):
        """No override → the manifest is <deployments>/<TARGET>-certs.yaml."""
        infra, manifest = self._scaffold(tmp_path, "certtest-certs.yaml")
        d = _Deploy(tmp_path)
        result = d.run(
            TARGET="certtest",
            CLUSTER_SPEC="certtest",
            FANGORN_INFRA_DIR=str(infra),
            FANGORN_REPO_ROOT=str(tmp_path),
            FANGORN_CERTS_DIR=str(tmp_path / "certs"),
        )
        assert result.returncode == 0, result.stderr
        assert f"--manifest\n{manifest}" in d.materialize_argv()

    def test_manifest_resolves_from_cluster_spec(self, tmp_path):
        """Shared-config fleet: with no <TARGET>-certs.yaml, the manifest resolves
        from <CLUSTER_SPEC>-certs.yaml — so review1..N sharing the `review` spec
        can own one review-certs.yaml instead of a silent skip."""
        infra, manifest = self._scaffold(tmp_path, "review-certs.yaml")
        d = _Deploy(tmp_path)
        result = d.run(
            TARGET="review7",
            CLUSTER_SPEC="review",
            FANGORN_INFRA_DIR=str(infra),
            FANGORN_REPO_ROOT=str(tmp_path),
            FANGORN_CERTS_DIR=str(tmp_path / "certs"),
        )
        assert result.returncode == 0, result.stderr
        assert f"--manifest\n{manifest}" in d.materialize_argv()


class TestSkipConfigGuard:
    """FANGORN_SKIP_CONFIG is a local-only seam; a real deploy must refuse it
    rather than roll the release to bare chart defaults."""

    def test_refused_for_non_local_mode(self, tmp_path):
        d = _Deploy(tmp_path)
        result = d.run(
            MODE="aws",
            TARGET="integ",
            CLUSTER_SPEC="integ",
            AWS_DEFAULT_REGION="us-east-1",
            AWS_ACCOUNT="123456789012",
        )
        assert result.returncode != 0
        assert "local test seam" in result.stderr
        assert not d.helm_ran_upgrade()


class TestOrdering:
    def test_materialize_runs_before_helm_upgrade(self, tmp_path):
        manifest = tmp_path / "custom-certs.yaml"
        manifest.write_text("caBundle:\n  secretName: x\n  file: ca.pem\n")
        certs_dir = tmp_path / "mycerts"
        certs_dir.mkdir()
        d = _Deploy(tmp_path)
        result = d.run(
            FANGORN_CERTS_MANIFEST=str(manifest),
            FANGORN_CERTS_DIR=str(certs_dir),
        )
        assert result.returncode == 0, result.stderr
        order = d.order()
        assert "materialize" in order
        assert "helm-upgrade" in order
        assert order.index("materialize") < order.index("helm-upgrade")


class TestMaterialGate:
    """A committed manifest but no cert material on the runner must not abort a
    redeploy of an already-provisioned cluster; it verifies instead."""

    def test_absent_material_switches_to_verify_only(self, tmp_path):
        manifest = tmp_path / "custom-certs.yaml"
        manifest.write_text("caBundle:\n  secretName: x\n  file: ca.pem\n")
        d = _Deploy(tmp_path)
        result = d.run(
            FANGORN_CERTS_MANIFEST=str(manifest),
            FANGORN_CERTS_DIR=str(tmp_path / "absent"),
        )
        assert result.returncode == 0, result.stderr
        assert "--verify-only" in d.materialize_argv()
        assert d.helm_ran_upgrade()

    def test_verify_only_failure_aborts_before_helm(self, tmp_path):
        manifest = tmp_path / "custom-certs.yaml"
        manifest.write_text("caBundle:\n  secretName: x\n  file: ca.pem\n")
        d = _Deploy(tmp_path)
        result = d.run(
            FANGORN_CERTS_MANIFEST=str(manifest),
            FANGORN_CERTS_DIR=str(tmp_path / "absent"),
            RECORDER_EXIT="1",
        )
        assert result.returncode != 0
        assert "--verify-only" in d.materialize_argv()
        assert not d.helm_ran_upgrade()

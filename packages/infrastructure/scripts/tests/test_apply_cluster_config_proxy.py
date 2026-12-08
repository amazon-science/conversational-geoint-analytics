"""Tests for the proxy-conditional ExternalSecret handling in apply-cluster-config.sh.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The bug this pins (R2-8): the per-service DB ExternalSecrets exist only in the
RDS Proxy topology (CDK creates a Secrets Manager secret per user for the proxy).
With no proxy those secrets don't exist, so applying the per-service ESOs — and
`kubectl wait`-ing on them — makes the platform phase hang and fail. The script
must apply platform-proxy-secrets.yaml and wait on the per-service ESOs ONLY when
FANGORN_DB_PROXY_ENABLED is not "false"; the base secrets are waited on always.

kubectl/envsubst/aws are stubbed on PATH so the test is offline and asserts only
the apply/wait decision, not a real cluster.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "apply-cluster-config.sh"
_INFRA = Path(__file__).resolve().parents[2]


def _run(
    tmp_path: Path,
    proxy_enabled: str | None,
    target: str = "integ",
    iam_auth: str | None = None,
) -> tuple[int, str]:
    """Run `apply-cluster-config.sh platform` (MODE=aws) with tools stubbed.

    Returns (exit_code, kubectl-invocation-log). The kubectl stub records every
    argv line so the test can see which `kubectl wait` / `kubectl apply` ran.
    Defaults to the real `integ` overlay (which ships platform-proxy-secrets.yaml);
    pass a different `target` (e.g. a scratch overlay with no proxy-secrets file)
    to exercise the file-absent path.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "kubectl.log"

    # Drain stdin (the piped YAML from `envsubst | kubectl apply`) so the
    # upstream `envsubst` doesn't take SIGPIPE under `set -o pipefail`.
    (bindir / "kubectl").write_text(
        f"#!/usr/bin/env bash\ncat >/dev/null 2>&1 || true\n"
        f'printf "kubectl %s\\n" "$*" >> "{log}"\nexit 0\n'
    )
    # envsubst is real if present, but stub to a plain cat so no env expansion is
    # needed and stdin (the piped YAML) is consumed like the real command.
    (bindir / "envsubst").write_text("#!/usr/bin/env bash\ncat\n")
    # The aws stub feeds export_infra_vars: it answers the iam-auth SSM lookup
    # with the requested value (empty → password topology) and every other
    # parameter with nothing, exactly like an account where only that
    # parameter exists.
    (bindir / "aws").write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$*" == *"iam-auth"* ]]; then echo "{iam_auth or ""}"; fi\n'
        "exit 0\n"
    )
    for f in ("kubectl", "envsubst", "aws"):
        (bindir / f).chmod(0o755)

    env = {
        "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(Path.home()),
        "TARGET": "integ",
        "MODE": "aws",
        # Skip the generator (needs node/tsx); feed the infra vars the script
        # would otherwise source from SSM.
        "FANGORN_SKIP_CONFIG": "true",
        "AWS_ACCOUNT": "123456789012",
        "AWS_DEFAULT_REGION": "us-east-1",
        "DB_PROXY_ENDPOINT": "proxy.example.rds.amazonaws.com",
        "DB_NAME": "fangorn",
    }
    env["TARGET"] = target
    if proxy_enabled is not None:
        env["FANGORN_DB_PROXY_ENABLED"] = proxy_enabled

    result = subprocess.run(  # nosec B607
        ["bash", str(_SCRIPT), "platform"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_INFRA),
    )
    return result.returncode, (log.read_text() if log.exists() else "")


PER_SERVICE = "warden-db-credentials-eso"
TEST_SEED_WAIT = (
    "kubectl wait externalsecret test-seed-secret "
    "-n fangorn-platform --for=condition=Ready --timeout=120s"
)
# Wait lists as the script emits them: auth secrets always; db-credentials
# appended only under password auth (with IAM auth no credential ESO exists).
BASE = "auth-secrets test-client-secrets db-credentials"
BASE_IAM = "auth-secrets test-client-secrets -n fangorn-platform"
# The convergence step under IAM auth: ESOs first, then the Secrets they target.
CONVERGE_ESO = (
    "kubectl delete externalsecret db-credentials warden-db-credentials-eso "
    "xylem-db-credentials-eso entmoot-db-credentials-eso "
    "capabilities-db-credentials-eso -n fangorn-platform --ignore-not-found"
)
CONVERGE_SECRET = (
    "kubectl delete secret fangorn-db-credentials warden-db-credentials "
    "xylem-db-credentials entmoot-db-credentials capabilities-db-credentials "
    "-n fangorn-platform --ignore-not-found"
)
# MLflow's credential Secret is db-init's own (never an ESO target), and it
# lives in the mlops namespace — a separate delete, or the password MLflow read
# at startup stays in the cluster after the switch to IAM auth.
CONVERGE_MLFLOW_SECRET = (
    "kubectl delete secret mlflow-db-credentials -n fangorn-mlops --ignore-not-found"
)
# The rendered name of db-init's Secrets Role/RoleBinding (fangorn.fullname of
# the "fangorn" release, plus -db-init), in both namespaces it was granted in.
CONVERGE_RBAC = [
    f"kubectl delete role,rolebinding fangorn-db-init -n {ns} --ignore-not-found"
    for ns in ("fangorn-platform", "fangorn-mlops")
]


def _applies(klog: str) -> list[str]:
    return [line for line in klog.splitlines() if line.startswith("kubectl apply")]


def _waits(klog: str) -> list[str]:
    return [line for line in klog.splitlines() if line.startswith("kubectl wait")]


class TestProxyEnabled:
    def test_waits_on_per_service_secrets(self, tmp_path):
        rc, klog = _run(tmp_path, proxy_enabled="true")
        assert rc == 0, klog
        # Base secrets always waited on.
        assert BASE in klog
        # Per-service ESOs applied and waited on.
        assert PER_SERVICE in klog

    def test_default_unset_is_proxy_on(self, tmp_path):
        # An env with no FANGORN_DB_PROXY_ENABLED (predates the toggle) must keep
        # the proxy behavior — wait on the per-service ESOs.
        rc, klog = _run(tmp_path, proxy_enabled=None)
        assert rc == 0, klog
        assert PER_SERVICE in klog


class TestProxyDisabled:
    def test_skips_per_service_secrets(self, tmp_path):
        rc, klog = _run(tmp_path, proxy_enabled="false")
        assert rc == 0, klog
        # Base secrets still waited on...
        assert BASE in klog
        # ...but the per-service ESOs are neither applied nor waited on (db-init
        # creates them directly in the no-proxy topology).
        assert PER_SERVICE not in klog


class TestIamAuthEnabled:
    def test_no_credential_secrets_applied_or_waited(self, tmp_path):
        # IAM database auth: pods mint per-connection tokens and DSNs are
        # passwordless plain config, so NO credential ESO may exist in the
        # cluster — neither the per-service ones nor db-credentials. db-init
        # reads Secrets Manager directly. Only the auth secrets remain.
        rc, klog = _run(tmp_path, proxy_enabled="true", iam_auth="true")
        assert rc == 0, klog
        # platform.yaml and integ's test-seed file; neither DB secrets file.
        assert len(_applies(klog)) == 2, klog
        assert not any(
            "db-credentials" in line for line in _applies(klog) + _waits(klog)
        )
        assert BASE_IAM in klog

    def test_converges_existing_clusters_eso_before_secret(self, tmp_path):
        # kubectl apply never prunes: a cluster that switched to IAM auth still
        # carries the credential ESOs an earlier run applied, and ESO keeps the
        # passwords projected. The script must delete them — ESO first, then
        # the Secret, or ESO recreates the Secret straight away.
        rc, klog = _run(tmp_path, proxy_enabled="true", iam_auth="true")
        assert rc == 0, klog
        lines = klog.splitlines()
        assert CONVERGE_ESO in lines, klog
        assert CONVERGE_SECRET in lines, klog
        assert lines.index(CONVERGE_ESO) < lines.index(CONVERGE_SECRET)
        assert CONVERGE_MLFLOW_SECRET in lines, klog

    def test_converges_db_init_secrets_rbac(self, tmp_path):
        # Hook resources are never pruned by helm upgrade, so the Secrets
        # get/create/patch grant db-init held under password auth would stay
        # bound to its ServiceAccount after the switch.
        rc, klog = _run(tmp_path, proxy_enabled="true", iam_auth="true")
        assert rc == 0, klog
        for line in CONVERGE_RBAC:
            assert line in klog.splitlines(), klog

    def test_iam_auth_false_keeps_the_password_path(self, tmp_path):
        # An explicit "false" from SSM must behave exactly like the parameter
        # being absent — the password topology with credential ESOs, and no
        # convergence deletes.
        rc, klog = _run(tmp_path, proxy_enabled="true", iam_auth="false")
        assert rc == 0, klog
        assert PER_SERVICE in klog
        assert BASE in klog
        assert "kubectl delete" not in klog


class TestPasswordAuthAppliesMasterCredential:
    def test_password_secrets_file_applied_and_waited(self, tmp_path):
        # Password auth: platform.yaml, platform-password-secrets.yaml (the
        # db-credentials ESO), platform-proxy-secrets.yaml and integ's
        # platform-test-seed-secrets.yaml are all applied, and db-credentials
        # is waited on.
        rc, klog = _run(tmp_path, proxy_enabled="true", iam_auth="false")
        assert rc == 0, klog
        assert len(_applies(klog)) == 4, klog
        assert BASE in klog


class TestProxyOnButNoSecretsFile:
    def test_proxy_on_without_secrets_file_does_not_wait(self, tmp_path):
        # The apply/wait-symmetry guard: proxy on (default) but the overlay ships
        # no platform-proxy-secrets.yaml. Nothing is applied, so nothing must be
        # waited on either — otherwise `kubectl wait` hangs 120s on ESOs that were
        # never created. Scaffold a scratch overlay with NO proxy-secrets file.
        scratch = _INFRA / "clusters" / "pytest-noproxyfile"
        scratch.mkdir(parents=True, exist_ok=True)
        # A minimal platform.yaml is enough; the script only cares that the
        # proxy-secrets file is ABSENT here. The password-secrets file is absent
        # too, so the same symmetry applies to db-credentials: not applied, not
        # waited on.
        (scratch / "platform.yaml").write_text("# scratch — no ExternalSecrets\n")
        try:
            rc, klog = _run(tmp_path, proxy_enabled="true", target="pytest-noproxyfile")
            assert rc == 0, klog
            assert BASE_IAM in klog
            assert "db-credentials" not in klog
            # No proxy-secrets file → per-service ESOs neither applied nor waited.
            assert PER_SERVICE not in klog
            # No test-seed file → only platform.yaml applied, nothing seed-waited.
            assert len(_applies(klog)) == 1, klog
            assert TEST_SEED_WAIT not in klog
        finally:
            import shutil

            shutil.rmtree(scratch, ignore_errors=True)


class TestTestSeedSecret:
    """The test-seed ExternalSecret is applied and waited on exactly where the
    overlay ships platform-test-seed-secrets.yaml, in either auth mode."""

    @pytest.mark.parametrize("iam_auth", ["true", "false"])
    def test_an_overlay_that_ships_it_applies_and_waits(
        self, tmp_path, iam_auth: str
    ) -> None:
        rc, klog = _run(tmp_path, proxy_enabled="true", iam_auth=iam_auth)
        assert rc == 0, klog
        assert TEST_SEED_WAIT in klog.splitlines(), klog

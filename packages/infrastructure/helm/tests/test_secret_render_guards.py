"""Two render-time secret guards in the fangorn chart.

Bug 1 — an optional, feature-gated secret name that renders empty produces
``name: ""`` in a manifest, which wedges the pod at rollout instead of failing
the deploy. The known case is ``icebergStorage.enabled=true`` with an empty
``icebergStorage.secretName``. The guard is ``required`` at the sites where the
name can legitimately render empty, so an enabled feature with no secret name
fails the render loudly, naming the field.

Bug 2 — the db-init hook Job invents a random password when a per-service
credential Secret is absent and ``ALTER USER``s it into PostgreSQL. That is right
when db-init owns the credential (``database.proxyEnabled=false``). In the RDS
Proxy topology the proxy holds its own copy synced by an ExternalSecret, so a
generated password rewrites the database user out from under it and breaks auth
— while the Job exits 0. db-init must generate only for a credential it owns;
otherwise it waits for the synced Secret with a bounded timeout and fails loudly.

The db-init test runs the shell that ``helm template`` produced against a fake
``kubectl`` — a behavioural claim, not a string match. No cluster, no network.
"""

from __future__ import annotations

import os
import shlex
import subprocess  # nosec B404
from pathlib import Path

from helm_test_helpers import CHART_PATH, CLUSTERS_DIR

LOCAL_VALUES = CLUSTERS_DIR / "local" / "values.yaml"

# A fake kubectl: logs every invocation and answers `get secret` from the
# environment, so a test can put the Secret there or keep it away.
_FAKE_KUBECTL = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_KUBECTL_LOG"
if [ "$1" != get ]; then exit 0; fi
if [ "${FAKE_SECRET_EXISTS:-0}" != 1 ]; then exit 1; fi
case "$*" in
    *POSTGRES_DSN*)
        printf '%s' 'postgres://u:p@h:5432/d?options=-csearch_path%3Dsvc' | base64 | tr -d '\\n'
        ;;
    *password*)
        printf '%s' 'existing-password' | base64 | tr -d '\\n'
        ;;
esac
exit 0
"""

# The create-secrets shell defines its helpers between these markers; the slice
# is the code under test, everything after it is the call sites.
_HELPERS_FROM = "await_secret() {"
_HELPERS_TO = "# Create credentials directory"


def _db_init_job(**sets: str) -> dict:
    import yaml

    args = [
        "helm",
        "template",
        "fangorn",
        str(CHART_PATH),
        "-f",
        str(LOCAL_VALUES),
        "--set",
        "dbInit.enabled=true",
        "--show-only",
        "templates/db-init-job.yaml",
    ]
    for key, value in sets.items():
        args += ["--set", f"{key}={value}"]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)  # nosec B603 B607
    assert result.returncode == 0, f"db-init render failed:\n{result.stderr}"
    jobs = [
        d for d in yaml.safe_load_all(result.stdout) if d and d.get("kind") == "Job"
    ]
    assert jobs, "db-init render produced no Job"
    return jobs[0]


def _create_secrets_script(job: dict) -> str:
    containers = [
        c
        for c in job["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "create-secrets"
    ]
    assert containers, "the db-init Job has no create-secrets container"
    return containers[0]["command"][-1]


class Run:
    def __init__(self, proc: subprocess.CompletedProcess[str], log: str):
        self.returncode = proc.returncode
        self.stderr = proc.stderr
        self._calls = [c for c in log.splitlines() if c]

    @property
    def generated(self) -> bool:
        """Did it invent a password? That is `kubectl create secret`, nothing else."""
        return any(c.startswith("create secret") for c in self._calls)


def _run_create_secret(
    tmp_path: Path,
    *,
    owned: bool,
    secret_present: bool,
    secret: str = "svc-db-credentials",
) -> Run:
    """Drive create_or_update_secret for one secret against a fake kubectl.

    `/credentials` becomes a writable dir and `sleep` a no-op, so the bounded
    wait does not cost two minutes; the shell is otherwise what helm rendered.
    """
    creds = tmp_path / "credentials"
    creds.mkdir(parents=True, exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(_FAKE_KUBECTL)
    kubectl.chmod(0o755)
    log = tmp_path / "kubectl.log"
    log.write_text("")

    script = _create_secrets_script(_db_init_job())
    assert _HELPERS_FROM in script and _HELPERS_TO in script, (
        "the credential helpers were renamed, so this test drives nothing"
    )
    body = script[script.index(_HELPERS_FROM) : script.index(_HELPERS_TO)].replace(
        "/credentials", str(creds)
    )
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -e\n"
        "sleep() { return 0; }\n"
        f"{body}\n"
        f"create_or_update_secret {shlex.quote(secret)} svc_user svc "
        f"{'true' if owned else 'false'}\n"
    )
    child_env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "NAMESPACE": "fangorn-platform",
        "DB_HOST": "db.invalid",
        "DB_PORT": "5432",
        "DB_NAME": "fangorn",
        "FAKE_KUBECTL_LOG": str(log),
        "FAKE_SECRET_EXISTS": "1" if secret_present else "0",
    }
    proc = subprocess.run(  # nosec B603 B607
        ["bash", str(driver)],
        capture_output=True,
        text=True,
        env=child_env,
        timeout=60,
    )
    return Run(proc, log.read_text())


def test_iceberg_enabled_without_secret_name_fails_render() -> None:
    """An enabled feature whose secret name is empty must fail the render naming
    the field, not emit `name: ""` and wedge the pod at rollout."""
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(CHART_PATH),
            "-f",
            str(LOCAL_VALUES),
            "--set",
            "icebergStorage.enabled=true",
            "--set",
            "icebergStorage.secretName=",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0, "empty iceberg secretName rendered cleanly"
    assert "icebergStorage.secretName" in result.stderr, result.stderr[-800:]


def test_iceberg_enabled_without_secret_name_fails_at_the_mcp_server_site() -> None:
    """The same guard must hold at the roots MCP-server site, not only at
    xylem.yaml. A full-chart render aborts at xylem.yaml first, so a lost guard
    on the roots site (which renders the identical secretKeyRef for every Roots
    connector) would pass this suite unnoticed. Rendering with xylem disabled
    makes the roots site the first to hit the empty name, pinning it directly."""
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(CHART_PATH),
            "-f",
            str(LOCAL_VALUES),
            "--set",
            "xylem.enabled=false",
            "--set",
            "icebergStorage.enabled=true",
            "--set",
            "icebergStorage.secretName=",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0, "empty iceberg secretName rendered cleanly at roots"
    assert "mcp-servers.yaml" in result.stderr, result.stderr[-800:]
    assert "icebergStorage.secretName" in result.stderr, result.stderr[-800:]


def test_db_init_generates_only_for_a_credential_it_owns(tmp_path) -> None:
    """proxyEnabled off ⇒ db-init owns the credential and generates it as before;
    proxyEnabled on ⇒ the credential is externally synced, so db-init must wait
    and fail loudly rather than generate over it, but honours one already present.
    """
    owned = _run_create_secret(tmp_path / "owned", owned=True, secret_present=False)
    assert owned.generated and owned.returncode == 0, (
        "a db-init-owned credential must be generated when absent"
    )

    foreign = _run_create_secret(
        tmp_path / "foreign", owned=False, secret_present=False
    )
    assert not foreign.generated, "db-init generated over an externally-synced secret"
    assert foreign.returncode != 0, (
        "an absent externally-synced secret must fail loudly"
    )
    assert "svc-db-credentials" in foreign.stderr, foreign.stderr[-800:]

    present = _run_create_secret(tmp_path / "present", owned=False, secret_present=True)
    assert not present.generated and present.returncode == 0, (
        "a present externally-synced secret must be reused, never regenerated"
    )


def test_db_init_call_sites_take_ownership_from_the_proxy_toggle() -> None:
    """The per-service credentials are owned only when the proxy is off; mlflow
    (direct Aurora, never proxied) is always owned."""
    off = _create_secrets_script(_db_init_job(**{"database.proxyEnabled": "false"}))
    on = _create_secrets_script(_db_init_job(**{"database.proxyEnabled": "true"}))
    assert '"warden_user" "warden" "true"' in off
    assert '"warden_user" "warden" "false"' in on
    assert '"mlflow_user" "mlflow" "true"' in off

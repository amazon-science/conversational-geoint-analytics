"""register-datasets.sh authenticates the way the other admin scripts do.

Its cognito branch looked for the client secret only in
`fangorn-cognito-credentials`/`client-secret`, which nothing creates. An
operator run of `bootstrap-env.sh` on a Cognito environment without
`COGNITO_CLIENT_SECRET` exported therefore always failed with "Cognito client
secret not found" — and `bootstrap-env.sh` swallows that failure, so the
reference datasets were silently left unregistered. The chain now matches
`register-servers.sh` and `configure-llm-policy.sh`: env var → legacy secret →
ESO-managed `fangorn-auth-secrets` → `describe-user-pool-client`.

These tests drive the real functions extracted from the shipped script, which
calls `main "$@"` at import and cannot be sourced, with the `_admin-lib.sh` it
sources. Only curl/kubectl/aws are
stubbed; jq and base64 are real.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "register-datasets.sh"
_ADMIN_LIB = _SCRIPT.parent / "_admin-lib.sh"

_CLEAN_ENV = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}

_STUBS = """
log_info()  { echo "INFO: $*"; }
log_error() { echo "ERROR: $*" >&2; }
log_warn()  { echo "WARN: $*"; }
"""

_COGNITO_CONFIG = (
    '{"authProvider":"cognito",'
    '"cognito":{"domain":"https://auth.example.com",'
    '"machineClientId":"client-abc"}}'
)


def _run_auth_token(env: dict[str, str], stubs: str) -> subprocess.CompletedProcess:
    """Drive get_auth_token, echo the AUTH_TOKEN it sets, preserve the status."""
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + stubs
        + f'\nsource "{_ADMIN_LIB}"\n'
        + extract_function(_SCRIPT, "get_auth_token")
        + "\nget_auth_token; rc=$?\n"
        + 'echo "AUTH_TOKEN=${AUTH_TOKEN:-}"\nexit $rc\n'
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_CLEAN_ENV, "CONFIG_JSON": _COGNITO_CONFIG, **env},
        timeout=60,
    )


class TestCognitoSecretResolution:
    def test_env_var_wins_without_touching_the_cluster(self):
        stub = """
kubectl() { echo "kubectl-should-not-run" >&2; return 1; }
aws()     { echo "aws-should-not-run" >&2; return 1; }
curl()    { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({"COGNITO_CLIENT_SECRET": "from-env"}, stub)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout
        assert "kubectl-should-not-run" not in r.stderr
        assert "aws-should-not-run" not in r.stderr

    def test_reads_the_eso_managed_secret(self):
        """The secret ESO actually creates — the case that was missing."""
        # base64 of "secret-from-eso".
        stub = """
kubectl() {
  case "$*" in
    *fangorn-auth-secrets*COGNITO_MACHINE_CLIENT_SECRET*) echo "c2VjcmV0LWZyb20tZXNv" ;;
    *) return 1 ;;
  esac
}
curl() { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({}, stub)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout

    def test_falls_back_to_describe_user_pool_client(self):
        stub = """
kubectl() { return 1; }
aws()     { echo "secret-from-cognito"; }
curl()    { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({"COGNITO_USER_POOL_ID": "us-east-1_ABC"}, stub)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "Resolving client secret from Cognito" in r.stdout
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout

    def test_a_none_secret_is_treated_as_absent(self):
        """A public client's `describe-user-pool-client` prints literal None."""
        stub = """
kubectl() { return 1; }
aws()     { echo "None"; }
curl()    { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_auth_token({"COGNITO_USER_POOL_ID": "us-east-1_ABC"}, stub)
        assert r.returncode != 0
        assert "Cognito client secret not found" in r.stderr

    def test_every_source_absent_fails_naming_what_was_tried(self):
        stub = """
kubectl() { return 1; }
aws()     { return 1; }
"""
        r = _run_auth_token({}, stub)
        assert r.returncode != 0
        combined = r.stdout + r.stderr
        for expected in (
            "COGNITO_CLIENT_SECRET",
            "fangorn-auth-secrets",
            "describe-user-pool-client",
        ):
            assert expected in combined, combined


_MAIN_STUBS = """
kubectl() { echo '{"authProvider":"keycloak","s3Bucket":"bucket"}'; }
wait_for_xylem() { return 0; }
get_auth_token() { AUTH_TOKEN=tok; }
curl() { echo "curl-should-not-run $*" >&2; return 1; }
register_dataset() { echo "REGISTER $2 $(echo "$3" | jq -r .dataset_id)"; }
"""


def _run_main(env: dict[str, str]) -> subprocess.CompletedProcess:
    """Drive load_config + main with the cluster and HTTP calls stubbed."""
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + "DATASETS_JSON=''\nS3_BUCKET=''\nCONFIG_JSON=''\n"
        + extract_function(_SCRIPT, "load_config")
        + "\n"
        + extract_function(_SCRIPT, "main")
        + "\n"
        + _MAIN_STUBS
        + "\nmain\n"
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_CLEAN_ENV, "FANGORN_GATEWAY_URL": "http://gw", **env},
        timeout=60,
    )


def _datasets_file(tmp_path: Path, entries: list[dict]) -> str:
    path = tmp_path / "datasets.json"
    path.write_text(json.dumps(entries))
    return str(path)


class TestWorkspaceTargeting:
    """Datasets go only into a named, existing workspace; none is created."""

    def test_never_creates_or_looks_up_a_workspace(self):
        text = _SCRIPT.read_text()
        assert "/api/v1/workspaces" not in text
        assert "workspace_type" not in text

    def test_no_datasets_file_is_nothing_to_register(self):
        r = _run_main({})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "nothing to register" in r.stdout

    def test_entry_workspace_id_is_used(self, tmp_path):
        file = _datasets_file(
            tmp_path,
            [{"workspace_id": "ws-team", "datasets": [{"dataset_id": "ais"}]}],
        )
        r = _run_main({"DATASETS_FILE": file})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "REGISTER ws-team ais" in r.stdout

    def test_workspace_id_env_overrides_the_file(self, tmp_path):
        file = _datasets_file(
            tmp_path,
            [{"workspace_id": "ws-file", "datasets": [{"dataset_id": "ais"}]}],
        )
        r = _run_main({"DATASETS_FILE": file, "WORKSPACE_ID": "ws-env"})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "REGISTER ws-env ais" in r.stdout

    def test_entry_with_only_a_name_fails_without_creating_anything(self, tmp_path):
        """A name used to resolve or create a public workspace; now it is refused."""
        file = _datasets_file(
            tmp_path,
            [{"workspace_name": "Reference Data", "datasets": [{"dataset_id": "x"}]}],
        )
        r = _run_main({"DATASETS_FILE": file})
        assert r.returncode == 1, r.stdout + r.stderr
        assert "no workspace_id" in r.stderr
        assert "REGISTER" not in r.stdout
        assert "curl-should-not-run" not in r.stderr

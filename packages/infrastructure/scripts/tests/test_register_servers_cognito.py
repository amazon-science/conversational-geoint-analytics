"""register-servers.sh must find the Cognito secret that actually exists.

The script looked for secret `fangorn-cognito-credentials` key `client-secret`,
which nothing in the repo creates. ESO creates `fangorn-auth-secrets` with
`COGNITO_MACHINE_CLIENT_SECRET`. CI never noticed because its pipeline exports
`COGNITO_CLIENT_SECRET` itself before calling the script — so the registration
phase of an operator-run `bootstrap-env.sh` could never authenticate, on any
Cognito environment.

The resolution order is now: env var → the legacy secret → the ESO secret →
`describe-user-pool-client` (what CI does) → fail with what was tried. These
tests drive the real function, extracted from the shipped script, because
`register-servers.sh` calls `main "$@"` at import time and cannot be sourced.
"""

from __future__ import annotations

import re
import shlex
import subprocess  # nosec B404
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "register-servers.sh"

_CLEAN_ENV = {
    # A deliberately empty PATH-ish environment: no kubectl, no aws. That is the
    # "every fallback exhausted" case, and it must fail with a useful message
    # rather than hang or emit an empty token.
    "PATH": "/usr/bin:/bin",
    "HOME": str(Path.home()),
}


def _extract_function(name: str) -> str:
    """Pull one shell function verbatim out of the shipped script.

    Brace-counting rather than a regex: the body contains nested blocks and
    strings. Keeps the test honest — it runs the real code, not a paraphrase.
    """
    text = _SCRIPT.read_text()
    start = text.index(f"{name}() {{")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(f"unbalanced braces extracting {name}")


_STUBS = """
log_info()  { echo "INFO: $*"; }
log_error() { echo "ERROR: $*" >&2; }
log_warn()  { echo "WARN: $*"; }
"""


def _run_token(env: dict[str, str], stubs: str = "") -> subprocess.CompletedProcess:
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + stubs
        + "\n"
        + _extract_function("resolve_cognito_client_secret")
        + "\n"
        + _extract_function("get_cognito_token")
        # Capture the status, echo the global the function sets, then exit with
        # the original status — otherwise the trailing echo masks a failure.
        + '\nget_cognito_token "https://auth.example.com" "client-abc"; rc=$?\n'
        + 'echo "AUTH_TOKEN=${AUTH_TOKEN:-}"\nexit $rc\n'
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_CLEAN_ENV, **env},
        timeout=60,
    )


class TestSecretResolution:
    def test_reads_the_eso_managed_secret(self):
        """The secret ESO actually creates — the case that was missing."""
        stub = """
kubectl() {
  # Only the ESO secret exists; the legacy lookup finds nothing.
  case "$*" in
    *fangorn-auth-secrets*COGNITO_MACHINE_CLIENT_SECRET*) echo "c2VjcmV0LWZyb20tZXNv" ;;
    *) return 1 ;;
  esac
}
curl() { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_token({}, stub)
        assert "fangorn-auth-secrets" in r.stdout, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout, (
            "the ESO secret was found but no token was minted from it:\n"
            + r.stdout
            + r.stderr
        )

    def test_falls_back_to_describe_user_pool_client(self):
        """What CI does, now available to an operator run too."""
        stub = """
kubectl() { return 1; }
aws() { echo "secret-from-cognito"; }
curl() { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_token({"COGNITO_USER_POOL_ID": "us-east-1_ABC"}, stub)
        assert "Resolving client secret from Cognito" in r.stdout, r.stdout + r.stderr
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout

    def test_env_var_wins_without_touching_the_cluster(self):
        stub = """
kubectl() { echo "kubectl-should-not-run" >&2; return 1; }
curl() { echo '{"access_token":"TOKEN_OK"}'; }
"""
        r = _run_token({"COGNITO_CLIENT_SECRET": "from-env"}, stub)
        assert "AUTH_TOKEN=TOKEN_OK" in r.stdout
        assert "kubectl-should-not-run" not in r.stderr

    def test_exhausting_every_fallback_fails_with_what_was_tried(self):
        """No secret anywhere: fail non-zero and name each source attempted.

        The old failure named only a secret nothing creates, which sent the
        operator looking for the wrong thing.
        """
        stub = """
kubectl() { return 1; }
aws() { return 1; }
"""
        r = _run_token({}, stub)
        assert r.returncode != 0, "resolution failed but the function returned success"
        combined = r.stdout + r.stderr
        assert "Tried:" in combined
        for expected in (
            "COGNITO_CLIENT_SECRET",
            "fangorn-auth-secrets",
            "describe-user-pool-client",
        ):
            assert expected in combined, (
                f"the diagnostic does not mention {expected}, so an operator "
                f"cannot tell which sources were checked:\n{combined}"
            )

    def test_a_none_secret_is_treated_as_absent(self):
        """`describe-user-pool-client` prints the literal "None" for a public
        client. Treating that as a secret would send an invalid Basic auth
        header and fail confusingly at the token endpoint instead of here."""
        stub = """
kubectl() { return 1; }
aws() { echo "None"; }
"""
        r = _run_token({"COGNITO_USER_POOL_ID": "us-east-1_ABC"}, stub)
        assert r.returncode != 0
        assert "not found" in (r.stdout + r.stderr).lower()


def _run_keycloak_token(
    tmp_path: Path, grant_type: str
) -> tuple[subprocess.CompletedProcess, str]:
    """Drive get_keycloak_token with a curl stub that logs its args and mints a
    token, so a test can assert both the grant-type guard and which grant the
    request actually carries. Returns (process, curl-arg-log)."""
    log = tmp_path / "curl.log"
    log.write_text("")
    stubs = (
        _STUBS
        + f'\ncurl() {{ printf "%s\\n" "$*" >> {shlex.quote(str(log))}; '
        + 'echo \'{"access_token":"TOK"}\'; }\n'
    )
    script = (
        "set -uo pipefail\n"
        + stubs
        + _extract_function("get_keycloak_token")
        + '\nget_keycloak_token "https://kc.example" "myrealm" "fangorn-api"; rc=$?\n'
        + 'echo "AUTH_TOKEN=${AUTH_TOKEN:-}"\nexit $rc\n'
    )
    proc = subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            **_CLEAN_ENV,
            "KEYCLOAK_GRANT_TYPE": grant_type,
            "MAX_RETRIES": "1",
            "RETRY_INTERVAL": "0",
        },
        timeout=30,
    )
    return proc, log.read_text()


class TestKeycloakGrantType:
    def test_hyphenated_typo_fails_loud_naming_the_value(self, tmp_path):
        """`client-credentials` (the hyphenated OAuth-docs spelling) must be
        rejected, not silently fall through to a password grant."""
        proc, curl_log = _run_keycloak_token(tmp_path, "client-credentials")
        assert proc.returncode != 0, "an invalid grant type was accepted"
        assert "Invalid KEYCLOAK_GRANT_TYPE" in proc.stderr
        assert "client-credentials" in proc.stderr
        assert curl_log == "", "the token endpoint was called despite a bad grant type"

    def test_password_grant_sends_password_request(self, tmp_path):
        proc, curl_log = _run_keycloak_token(tmp_path, "password")
        assert proc.returncode == 0, proc.stderr
        assert "AUTH_TOKEN=TOK" in proc.stdout
        assert "grant_type=password" in curl_log
        assert "username=" in curl_log

    def test_client_credentials_grant_omits_user_password(self, tmp_path):
        """The client_credentials branch must post grant_type=client_credentials
        with the client secret and NO username/password — otherwise the value
        validates but the request is still a password grant."""
        proc, curl_log = _run_keycloak_token(tmp_path, "client_credentials")
        assert proc.returncode == 0, proc.stderr
        assert "AUTH_TOKEN=TOK" in proc.stdout
        assert "grant_type=client_credentials" in curl_log
        assert "username=" not in curl_log
        assert "password=" not in curl_log


class TestScriptStillDefinesTheChain:
    """Guard the extraction above against a rename or a reordering."""

    def test_resolution_order_is_intact(self):
        text = _SCRIPT.read_text()
        body = _extract_function("resolve_cognito_client_secret")
        # env var first, then the two secrets, then Cognito.
        order = [
            body.index("COGNITO_CLIENT_SECRET:-"),
            body.index("client-secret"),
            body.index("COGNITO_MACHINE_CLIENT_SECRET"),
            body.index("describe-user-pool-client"),
        ]
        assert order == sorted(order), (
            "the secret-resolution order changed; a cheaper source must be tried "
            "before an AWS API call"
        )
        assert "fangorn-auth-secrets" in text

    def test_none_guard_present(self):
        assert re.search(
            r'==\s*"None"', _extract_function("resolve_cognito_client_secret")
        ), (
            "the literal-None guard is gone; a public client's 'None' would be "
            "used as a real secret"
        )

"""register-servers.sh validates KEYCLOAK_GRANT_TYPE up front.

The token dispatch is ``== client_credentials`` else password, so an
unrecognised value (notably the hyphenated ``client-credentials`` typo) would
silently fall back to a password grant with admin/admin — a 401 against an
external realm. The guard rejects anything but ``password`` /
``client_credentials`` before dispatch. `make register-servers-job` now passes
this value through `envsubst` from a Makefile variable — a third place it can be
misspelled — so it is worth pinning.

Like the cognito tests, this drives the real ``get_keycloak_token`` extracted
from the shipped script (which calls ``main "$@"`` at import and can't be
sourced).
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "register-servers.sh"
_CLEAN_ENV = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}

_STUBS = """
log_info()  { echo "INFO: $*"; }
log_error() { echo "ERROR: $*" >&2; }
log_warn()  { echo "WARN: $*"; }
curl()      { echo '{"access_token":"stub"}'; }   # never actually reached for the invalid case
"""


def _extract_function(name: str) -> str:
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


def _run(grant_type: str) -> subprocess.CompletedProcess:
    script = (
        "set -uo pipefail\n"
        + _STUBS
        + _extract_function("get_keycloak_token")
        + f'\nKEYCLOAK_GRANT_TYPE="{grant_type}" '
        + 'get_keycloak_token "https://kc.example.com" "fangorn" "fangorn-api"; '
        + "exit $?\n"
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=_CLEAN_ENV,
        timeout=60,
    )


class TestGrantTypeValidation:
    def test_hyphenated_typo_is_rejected_naming_the_value(self):
        r = _run("client-credentials")
        assert r.returncode != 0
        assert "Invalid KEYCLOAK_GRANT_TYPE" in r.stderr
        assert "client-credentials" in r.stderr

    def test_password_passes_validation(self):
        # May still fail later (stubbed curl), but must NOT hit the guard.
        assert "Invalid KEYCLOAK_GRANT_TYPE" not in _run("password").stderr

    def test_client_credentials_passes_validation(self):
        assert "Invalid KEYCLOAK_GRANT_TYPE" not in _run("client_credentials").stderr

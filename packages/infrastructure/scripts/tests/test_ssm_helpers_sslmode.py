"""Tests for the DB TLS mode in ssm-helpers.sh::export_infra_vars.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The bug this pins: the old heuristic set DB_SSL_MODE to an EMPTY string when the
DB host equalled the cluster endpoint (i.e. no RDS Proxy), producing a plaintext
DSN. Once the proxy became optional, that path was reachable in a normal deploy.
TLS is now enforced at the Aurora engine (rds.force_ssl=1) in every topology, so
the DSN must ALWAYS require it — proxy or not, IAM or not.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

_HELPERS = Path(__file__).resolve().parents[1] / "ssm-helpers.sh"


def _run_export(ssm_values: dict[str, str]) -> dict[str, str]:
    """Source ssm-helpers.sh with get_ssm stubbed, then read the exports.

    Stubbing get_ssm keeps the test offline: the function under test only shapes
    the values, it does not need real SSM. `${SSM}/x` lookups resolve from the
    provided dict; anything absent falls through to the function's own default.
    """
    cases = "\n".join(
        f'    "{key}") echo "{value}" ;;' for key, value in ssm_values.items()
    )
    script = f"""
    set -euo pipefail
    get_ssm() {{
        case "$1" in
{cases}
        *) return 1 ;;
        esac
    }}
    source "{_HELPERS}"
    export_infra_vars "/fangorn/test"
    echo "DB_SSL_MODE=${{DB_SSL_MODE}}"
    echo "DB_PROXY_ENDPOINT=${{DB_PROXY_ENDPOINT}}"
    echo "DB_IAM_AUTH=${{DB_IAM_AUTH}}"
    """
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)  # nosec B607
    assert result.returncode == 0, result.stderr
    out: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            out[key] = value
    return out


# The four topologies that used to route through the heuristic. In the buggy
# version, the "direct connection" rows (proxy endpoint == host) produced an
# empty sslmode. All four must now require TLS.
@pytest.mark.parametrize(
    "label,ssm",
    [
        (
            "proxy + iam auth (review/integ)",
            {
                "/fangorn/test/database/endpoint": "cluster.example.rds.amazonaws.com",
                "/fangorn/test/database/proxy-endpoint": "proxy.example.rds.amazonaws.com",
                "/fangorn/test/database/name": "fangorn",
                "/fangorn/test/database/iam-auth": "true",
            },
        ),
        (
            "proxy + password auth",
            {
                "/fangorn/test/database/endpoint": "cluster.example.rds.amazonaws.com",
                "/fangorn/test/database/proxy-endpoint": "proxy.example.rds.amazonaws.com",
                "/fangorn/test/database/name": "fangorn",
                "/fangorn/test/database/iam-auth": "false",
            },
        ),
        (
            "no proxy — direct to cluster (the old plaintext path)",
            {
                "/fangorn/test/database/endpoint": "cluster.example.rds.amazonaws.com",
                # proxy-endpoint absent → falls back to the cluster endpoint,
                # so host == proxy endpoint: exactly the case that used to
                # yield an empty sslmode.
                "/fangorn/test/database/name": "fangorn",
                "/fangorn/test/database/iam-auth": "false",
            },
        ),
        (
            "no proxy + iam-auth parameter absent (older env)",
            {
                "/fangorn/test/database/endpoint": "cluster.example.rds.amazonaws.com",
                "/fangorn/test/database/name": "fangorn",
            },
        ),
    ],
)
def test_sslmode_is_always_require(label, ssm):
    result = _run_export(ssm)
    assert result["DB_SSL_MODE"] == "require", f"{label}: DSN would be plaintext"


def test_direct_connection_is_never_plaintext():
    # The specific regression, asserted head-on: host == proxy endpoint (no
    # proxy) must NOT produce an empty sslmode.
    result = _run_export({
        "/fangorn/test/database/endpoint": "cluster.example.rds.amazonaws.com",
        "/fangorn/test/database/name": "fangorn",
        "/fangorn/test/database/iam-auth": "false",
    })
    assert result["DB_PROXY_ENDPOINT"] == result.get("DB_PROXY_ENDPOINT")  # sanity
    assert result["DB_SSL_MODE"] != "", "empty sslmode = the plaintext-DSN bug"
    assert result["DB_SSL_MODE"] == "require"

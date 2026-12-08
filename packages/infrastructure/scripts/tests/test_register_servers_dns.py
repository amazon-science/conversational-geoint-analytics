"""register-servers.sh must tell a DNS failure apart from an unhealthy Xylem.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

`curl -sf` collapses "the host does not resolve", "TLS failed", 404 and 503 into
one indistinguishable failure. When external-dns deleted the gateway's A record,
this loop reported `Xylem failed to become healthy after 30 attempts` and spent
five minutes doing it — naming the one component that was fine.

So the loop now reports the HTTP status and curl's exit code, and stops on exit 6
(could not resolve host) instead of retrying something no amount of waiting fixes.
The status/exit-code split is easy to get subtly wrong under `set -e` — dropping
`-f` is what makes a 503 exit 0 and keep retrying — so both halves are pinned
here.

Like the other register-servers suites, this drives the real `wait_for_xylem`
extracted from the shipped script (which calls `main "$@"` at import and cannot be
sourced).
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "register-servers.sh"
_CLEAN_ENV = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}


def _run(status: str, curl_exit: int, max_retries: int = 3):
    """Drive wait_for_xylem against a curl that answers `status` and exits `curl_exit`.

    `sleep` prints instead of sleeping, so a test can assert that the fail-fast
    path took no retry interval at all.
    """
    script = f"""
set -uo pipefail
log_info()  {{ echo "INFO: $*"; }}
log_error() {{ echo "ERROR: $*" >&2; }}
log_warn()  {{ echo "WARN: $*"; }}
curl()      {{ echo "{status}"; return {curl_exit}; }}
sleep()     {{ echo "SLEPT $*"; }}
{extract_function(_SCRIPT, "wait_for_health")}
{extract_function(_SCRIPT, "wait_for_xylem")}
MAX_RETRIES={max_retries} RETRY_INTERVAL=1 \
    wait_for_xylem "https://fangorn-integ.example.com/xylem"
exit $?
"""
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=_CLEAN_ENV,
        timeout=60,
    )


class TestUnresolvableHostFailsFast:
    def test_it_names_dns_rather_than_xylem(self):
        result = _run(status="000", curl_exit=6)
        assert result.returncode != 0
        assert "DNS failure, not an unhealthy Xylem" in result.stderr
        assert "external-dns" in result.stderr

    def test_it_does_not_retry(self):
        """Nothing a retry can fix, and 30 attempts hide the cause for 5 minutes."""
        result = _run(status="000", curl_exit=6, max_retries=30)
        assert "SLEPT" not in result.stdout, result.stdout
        assert "Attempt 1/30" not in result.stdout


class TestAnUnhealthyServiceStillRetries:
    def test_a_503_is_retried_and_reported_with_its_status(self):
        # Dropping `-f` is what makes a 503 exit 0 rather than failing the command;
        # restoring it would send every non-200 down the fail-fast path above.
        result = _run(status="503", curl_exit=0)
        assert result.returncode != 0
        assert "SLEPT 1" in result.stdout
        assert "HTTP 503" in result.stdout
        assert "HTTP 503" in result.stderr
        assert "DNS failure" not in result.stderr

    def test_a_transport_failure_that_is_not_dns_is_retried(self):
        # Exit 28 is a timeout: the host resolves, so waiting may still help.
        result = _run(status="000", curl_exit=28)
        assert result.returncode != 0
        assert "SLEPT 1" in result.stdout
        assert "curl exit 28" in result.stderr
        assert "DNS failure" not in result.stderr


class TestAHealthyServicePasses:
    def test_a_200_returns_success_on_the_first_attempt(self):
        result = _run(status="200", curl_exit=0)
        assert result.returncode == 0, result.stderr
        assert "Xylem is healthy" in result.stdout
        assert "SLEPT" not in result.stdout

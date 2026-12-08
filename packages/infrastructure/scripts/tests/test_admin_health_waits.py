"""The admin scripts' health waits are bounded and stop on a DNS failure.

`register-datasets.sh` (`wait_for_xylem`) and `configure-llm-policy.sh`
(`wait_for_entmoot`) probed with a bare `curl -sf`: no `--max-time`, so one
probe could stall for curl's 300 s default, and "host does not resolve" looked
like "not ready", so a missing DNS record burned every retry before a
misleading "not healthy" error. They now probe the way `register-servers.sh`
does (see `test_register_servers_dns.py`): bounded, status and curl exit code
kept apart, and exit 6 stops the wait at once.

Both are thin wrappers over `_admin-lib.sh::wait_for_health`. These drive the
real wrappers extracted from the shipped scripts, with the lib sourced, against a
stub `curl` that records its arguments.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPTS = Path(__file__).resolve().parents[1]

_WAITS = [
    pytest.param("register-datasets.sh", "wait_for_xylem", "Xylem", id="xylem"),
    pytest.param(
        "configure-llm-policy.sh", "wait_for_entmoot", "Entmoot", id="entmoot"
    ),
]


def _run(
    tmp_path: Path,
    script: str,
    function: str,
    status: str,
    curl_exit: int,
    max_retries: int = 3,
) -> tuple[subprocess.CompletedProcess, str]:
    """Drive the wait against a curl answering `status` and exiting `curl_exit`.

    `sleep` prints instead of sleeping, so a test can count the retries taken.
    Returns the result and the curl calls made (the script discards curl's
    stderr, so the stub logs to a file).
    """
    log = tmp_path / "curl.log"
    log.touch()
    harness = f"""
set -uo pipefail
log_info()  {{ echo "INFO: $*"; }}
log_warn()  {{ echo "WARN: $*"; }}
log_error() {{ echo "ERROR: $*" >&2; }}
sleep() {{ echo "SLEPT"; }}
curl() {{ echo "CURL $*" >> "$CURL_LOG"; printf '%s' "{status}"; return {curl_exit}; }}
MAX_RETRIES={max_retries}
source "{_SCRIPTS / "_admin-lib.sh"}"
{extract_function(_SCRIPTS / script, function)}
{function} "https://fangorn.example.com/svc"
"""
    result = subprocess.run(  # nosec B603
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "CURL_LOG": str(log)},
        timeout=30,
    )
    return result, log.read_text()


@pytest.mark.parametrize(("script", "function", "service"), _WAITS)
class TestHealthWait:
    def test_each_probe_is_bounded(
        self, tmp_path: Path, script: str, function: str, service: str
    ):
        result, calls = _run(tmp_path, script, function, "200", 0)
        assert result.returncode == 0, result.stderr
        assert "--max-time 10" in calls

    def test_a_dns_failure_stops_at_once(
        self, tmp_path: Path, script: str, function: str, service: str
    ):
        result, calls = _run(tmp_path, script, function, "000", 6, max_retries=5)
        assert result.returncode != 0
        assert "DNS failure" in result.stderr
        assert f"not an unhealthy {service}" in result.stderr
        assert "SLEPT" not in result.stdout
        assert calls.count("CURL ") == 1

    def test_an_unhealthy_service_retries_then_names_the_status(
        self, tmp_path: Path, script: str, function: str, service: str
    ):
        result, _ = _run(tmp_path, script, function, "503", 0, max_retries=3)
        assert result.returncode != 0
        assert result.stdout.count("SLEPT") == 2
        assert "HTTP 503" in result.stderr

    def test_a_timeout_keeps_retrying(
        self, tmp_path: Path, script: str, function: str, service: str
    ):
        """Exit 28 (timed out) is transient, unlike a DNS failure."""
        result, _ = _run(tmp_path, script, function, "000", 28, max_retries=3)
        assert result.returncode != 0
        assert result.stdout.count("SLEPT") == 2
        assert "curl exit 28" in result.stderr

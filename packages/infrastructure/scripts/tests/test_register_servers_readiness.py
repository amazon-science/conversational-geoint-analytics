"""register-servers.sh must wait for a roots server without a direct gateway route.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Run from a host (`make dev`), the gateway serves no `/roots/*` route unless
`roots.exposeDirectRoutes` is set. Xylem's registration call is the readiness
probe instead: it introspects the in-cluster endpoint and answers 503 while the
server is unreachable, and the script retries it `waitTimeout` times, 5s apart.

Drives the real `register_when_ready` extracted from the shipped script.
"""

from __future__ import annotations

import shlex
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "register-servers.sh"
_CLEAN_ENV = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}
_ENDPOINT = "http://fangorn-roots-analytics.fangorn-platform.svc:8000/mcp"


def _run(
    tmp_path: Path, *, gateway_url: str, fails: int, wait_timeout: int = 5
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Register one server with a curl that answers 503 `fails` times, then OK.

    Every curl invocation's arguments are logged, so a test can assert which URLs
    the script touched. `sleep` prints instead of sleeping.
    """
    log = tmp_path / "curl.log"
    count = tmp_path / "count"
    count.write_text("0")
    script = f"""
set -uo pipefail
log_info()  {{ echo "INFO: $*"; }}
log_error() {{ echo "ERROR: $*" >&2; }}
log_warn()  {{ echo "WARN: $*"; }}
sleep()     {{ echo "SLEPT $*"; }}
curl() {{
    {{ printf '%s ' "$@" | tr '\\n' ' '; echo; }} >> {shlex.quote(str(log))}
    local n=$(( $(cat {shlex.quote(str(count))}) + 1 ))
    echo "$n" > {shlex.quote(str(count))}
    local code=201
    if (( n <= {fails} )); then code=503; fi
    case "$*" in
        *"-o /dev/null"*) printf '%s' "${{code/201/406}}" ;;
        *) printf '{{}}\\n%s' "$code" ;;
    esac
}}
AUTH_TOKEN=t AUTH_WORKSPACE=ws
{extract_function(_SCRIPT, "wait_for_mcp_server")}
{extract_function(_SCRIPT, "register_server")}
{extract_function(_SCRIPT, "register_when_ready")}
register_when_ready {shlex.quote(gateway_url)} "http://localhost:3000/xylem" \
    roots-platform-analytics "Roots Analytics" {shlex.quote(_ENDPOINT)} {wait_timeout} "" false
exit $?
"""
    result = subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=_CLEAN_ENV,
        timeout=60,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


class TestThroughTheGateway:
    def test_no_direct_roots_route_is_called(self, tmp_path: Path) -> None:
        result, calls = _run(tmp_path, gateway_url="http://localhost:3000", fails=0)
        assert result.returncode == 0, result.stderr
        assert calls, "registration made no request at all"
        assert not [c for c in calls if "/roots/" in c], calls

    def test_it_registers_the_in_cluster_endpoint_via_xylem(
        self, tmp_path: Path
    ) -> None:
        result, calls = _run(tmp_path, gateway_url="http://localhost:3000", fails=0)
        assert result.returncode == 0, result.stderr
        assert len(calls) == 1
        assert "http://localhost:3000/xylem/api/v1/gateway/servers" in calls[0]
        assert _ENDPOINT in calls[0]

    def test_an_unready_server_is_retried_until_it_answers(
        self, tmp_path: Path
    ) -> None:
        result, calls = _run(
            tmp_path, gateway_url="http://localhost:3000", fails=3, wait_timeout=5
        )
        assert result.returncode == 0, result.stderr
        assert len(calls) == 4
        assert result.stdout.count("SLEPT 5") == 3

    def test_the_wait_is_bounded_by_wait_timeout(self, tmp_path: Path) -> None:
        result, calls = _run(
            tmp_path, gateway_url="http://localhost:3000", fails=99, wait_timeout=4
        )
        assert result.returncode != 0
        assert len(calls) == 4
        assert "HTTP 503" in result.stderr


class TestInCluster:
    def test_it_probes_the_endpoint_directly_then_registers(
        self, tmp_path: Path
    ) -> None:
        result, calls = _run(tmp_path, gateway_url="", fails=1)
        assert result.returncode == 0, result.stderr
        assert _ENDPOINT in calls[0]
        assert "/api/v1/gateway/servers" not in calls[0]
        assert "/api/v1/gateway/servers" in calls[-1]

    def test_a_server_that_never_answers_is_skipped(self, tmp_path: Path) -> None:
        result, calls = _run(tmp_path, gateway_url="", fails=99, wait_timeout=2)
        assert result.returncode != 0
        assert "Skipping Roots Analytics" in result.stdout
        assert not [c for c in calls if "/api/v1/gateway/servers" in c]

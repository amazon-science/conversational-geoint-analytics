"""register-servers.sh fails the run when a server this release ships is not registered.

A platform server (one the chart deploys) or Xylem's own workspace server that
never became ready, or that Xylem refused, is a deployment without it: the run
exits non-zero and names it. A server whose component is tagged ``external``
reaches a public host that may only be unavailable, so it is named in a warning
and the run still succeeds.

Drives the shipped ``main`` with the helpers it calls stubbed.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "register-servers.sh"
_CLEAN_ENV = {
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    "HOME": str(Path.home()),
}
_CONFIG = {
    "xylemUrl": "http://fangorn-xylem:8000",
    "wardenUrl": "http://fangorn-warden:8000",
    "authProvider": "keycloak",
}
_SERVERS = [
    {
        "id": "roots-geospatial-geoprocessing",
        "name": "Geospatial",
        "endpoint": "http://fangorn-roots-geospatial-geoprocessing:8000/mcp",
        "external": False,
    },
    {
        "id": "roots-geospatial-esri-1",
        "name": "ESRI 1",
        "endpoint": "http://fangorn-roots-geospatial-esri-1:8000/mcp",
        "external": True,
    },
]


def _status(is_ok: bool) -> int:
    return 0 if is_ok else 1


def _run_main(
    *,
    failing: tuple[str, ...] = (),
    is_workspace_ready: bool = True,
    is_workspace_registered: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run ``main`` against stubs where only the given registrations fail.

    Args:
        failing: Ids from servers.json whose registration fails.
        is_workspace_ready: Whether Xylem's workspace server answers.
        is_workspace_registered: Whether Xylem accepts the workspace server.

    Returns:
        The finished run.
    """
    failing_ids = "|".join(failing) or "__none__"
    script = f"""
set -euo pipefail
log_info()  {{ echo "INFO: $*"; }}
log_warn()  {{ echo "WARN: $*"; }}
log_error() {{ echo "ERROR: $*"; }}
load_config_from_configmap() {{
    CONFIG_JSON='{json.dumps(_CONFIG)}'
    SERVERS_JSON='{json.dumps(_SERVERS)}'
}}
detect_local_mode() {{ return 1; }}
wait_for_xylem() {{ :; }}
get_auth_token() {{ :; }}
resolve_auth_workspace() {{ :; }}
prune_removed_servers() {{ :; }}
curl() {{ return 1; }}
register_when_ready() {{
    case "$3" in {failing_ids}) return 1 ;; esac
}}
wait_for_mcp_server() {{ return {_status(is_workspace_ready)}; }}
register_xylem_workspace() {{ return {_status(is_workspace_registered)}; }}
{extract_function(_SCRIPT, "main")}
main
"""
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=_CLEAN_ENV,
        timeout=60,
    )


class TestEveryServerRegistered:
    def test_the_run_succeeds(self) -> None:
        run = _run_main()

        assert run.returncode == 0, run.stdout + run.stderr
        assert "not registered" not in run.stdout
        assert "Server registration complete" in run.stdout


class TestAnUnregisteredPlatformServerFailsTheRun:
    def test_a_platform_server_that_fails_is_named(self) -> None:
        run = _run_main(failing=("roots-geospatial-geoprocessing",))

        assert run.returncode != 0
        assert (
            "Platform servers not registered: roots-geospatial-geoprocessing"
            in run.stdout
        )
        assert "Server registration complete" not in run.stdout

    def test_the_workspace_server_refused_fails_the_run(self) -> None:
        run = _run_main(is_workspace_registered=False)

        assert run.returncode != 0
        assert "Platform servers not registered: xylem-workspace" in run.stdout

    def test_the_workspace_server_never_ready_fails_the_run(self) -> None:
        run = _run_main(is_workspace_ready=False)

        assert run.returncode != 0
        assert "Platform servers not registered: xylem-workspace" in run.stdout


class TestAnUnregisteredExternalServerOnlyWarns:
    def test_the_run_succeeds_naming_it(self) -> None:
        run = _run_main(failing=("roots-geospatial-esri-1",))

        assert run.returncode == 0, run.stdout + run.stderr
        assert "WARN: External servers not registered" in run.stdout
        assert (
            "roots-geospatial-esri-1"
            in run.stdout.split("External servers not registered")[1]
        )
        assert "Platform servers not registered" not in run.stdout

    def test_beside_a_platform_failure_only_the_platform_server_fails_it(
        self,
    ) -> None:
        run = _run_main(
            failing=("roots-geospatial-geoprocessing", "roots-geospatial-esri-1")
        )

        assert run.returncode != 0
        assert (
            "Platform servers not registered: roots-geospatial-geoprocessing\n"
            in run.stdout
        )
        assert (
            "roots-geospatial-esri-1"
            in run.stdout.split("External servers not registered")[1]
        )

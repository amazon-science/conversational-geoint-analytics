"""Static tests for ``fixtures/_upstream_probe.py``.

Runs a real inner pytest session with the annotate hook and a stubbed probe
(no kubectl, no cluster, no network) and pins the contract: an ESRI- or
OGC-gated failure stays FAILED whatever the upstream state, and only gains a label.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fixtures import _upstream_probe

pytestmark = pytest.mark.static

_INTEGRATION_DIR = Path(__file__).resolve().parent.parent

_CONFTEST = """
import pytest
from fixtures import _upstream_probe

_upstream_probe._probe = lambda component, script: {
    "roots-geospatial-esri-1": "UNREACHABLE https://arcgis.example/ (ConnectError: down)",
    "roots-geospatial-esri-2": "REACHABLE https://noaa.example/ (HTTP 200)",
    "roots-geospatial-ogc-noaa": "UNREACHABLE https://wfs.example/ (HTTP 503)",
    "roots-geospatial-ogc-usgs": "REACHABLE https://usgs.example/ (HTTP 200)",
}[component]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    _upstream_probe.annotate_report(item, outcome.get_result())


def pytest_terminal_summary(terminalreporter):
    _upstream_probe.write_summary(terminalreporter)


@pytest.fixture
def require_roots_geospatial_esri_1():
    pass


@pytest.fixture
def require_roots_geospatial_esri_2():
    pass


@pytest.fixture
def require_ogc_noaa():
    pass


@pytest.fixture
def require_ogc_usgs():
    pass


@pytest.fixture
def broken_gate_esri_1(require_roots_geospatial_esri_1):
    raise RuntimeError("gate failed")
"""

_TESTS = """
import pytest


def test_server_1_down_fails(require_roots_geospatial_esri_1):
    assert False, "xylem regression"


def test_server_2_up_fails(require_roots_geospatial_esri_2):
    assert False, "real bug"


def test_server_1_down_passes(require_roots_geospatial_esri_1):
    pass


def test_setup_error_stays_error(broken_gate_esri_1):
    pass


def test_ogc_noaa_down_fails(require_ogc_noaa):
    assert False, "xylem regression"


def test_ogc_usgs_up_fails(require_ogc_usgs):
    assert False, "real bug"


def test_ogc_noaa_down_passes(require_ogc_noaa):
    pass


def test_ogc_both_fails(require_ogc_noaa, require_ogc_usgs):
    assert False, "both"


def test_esri_and_ogc_down_fails(require_roots_geospatial_esri_1, require_ogc_noaa):
    assert False, "both families"


def test_not_esri_fails():
    assert False, "unrelated"


@pytest.mark.flaky(reruns=1)
def test_server_1_down_passes_on_rerun(require_roots_geospatial_esri_1, request):
    marker = request.config.rootpath / "rerun_marker"
    if not marker.exists():
        marker.write_text("failed once")
        assert False, "transient blip"
"""


@pytest.fixture(scope="module")
def inner_output(tmp_path_factory: pytest.TempPathFactory) -> str:
    suite = tmp_path_factory.mktemp("esri_upstream")
    (suite / "conftest.py").write_text(_CONFTEST)
    (suite / "test_inner.py").write_text(_TESTS)
    env = {**os.environ, "PYTHONPATH": str(_INTEGRATION_DIR)}
    result = subprocess.run(  # noqa: S603 - fixed argv, sys.executable
        [sys.executable, "-m", "pytest", str(suite), "-p", "no:cacheprovider", "-rA"],
        cwd=suite,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout


def _outcome(output: str, name: str) -> str:
    for line in output.splitlines():
        head, _, rest = line.partition(" ")
        if head in {"PASSED", "FAILED", "ERROR", "SKIPPED"} and name in rest:
            return head
    raise AssertionError(f"no outcome for {name} in:\n{output}")


class TestOutcomeNeverChanges:
    def test_failure_with_upstream_down_stays_failed(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_server_1_down_fails") == "FAILED"

    def test_failure_with_upstream_up_stays_failed(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_server_2_up_fails") == "FAILED"

    def test_pass_with_upstream_down_stays_passed(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_server_1_down_passes") == "PASSED"

    def test_setup_error_stays_error(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_setup_error_stays_error") == "ERROR"

    def test_ogc_failure_with_upstream_down_stays_failed(
        self, inner_output: str
    ) -> None:
        assert _outcome(inner_output, "test_ogc_noaa_down_fails") == "FAILED"

    def test_ogc_failure_with_upstream_up_stays_failed(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_ogc_usgs_up_fails") == "FAILED"

    def test_ogc_pass_with_upstream_down_stays_passed(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_ogc_noaa_down_passes") == "PASSED"

    def test_nothing_skipped(self, inner_output: str) -> None:
        assert "skipped" not in inner_output.splitlines()[-1]


class TestLabel:
    def test_failure_report_carries_probe_result(self, inner_output: str) -> None:
        assert "ESRI upstream (probed from connector pod)" in inner_output
        assert (
            "roots-geospatial-esri-1: UNREACHABLE https://arcgis.example/"
            in inner_output
        )
        assert (
            "roots-geospatial-esri-2: REACHABLE https://noaa.example/" in inner_output
        )

    def test_ogc_failure_report_carries_its_own_section(
        self, inner_output: str
    ) -> None:
        assert "OGC upstream (probed from connector pod)" in inner_output
        assert (
            "roots-geospatial-ogc-noaa: UNREACHABLE https://wfs.example/"
            in inner_output
        )
        assert (
            "roots-geospatial-ogc-usgs: REACHABLE https://usgs.example/" in inner_output
        )

    def test_summary_lists_only_unreachable_failures(self, inner_output: str) -> None:
        summary = inner_output.split("-gated FAILURE(S)", 1)[1]
        summary = summary.split("short test summary info", 1)[0]
        assert "test_server_1_down_fails" in summary
        assert "test_setup_error_stays_error" in summary
        assert "test_server_2_up_fails" not in summary
        assert "test_server_1_down_passes" not in summary

    def test_summary_lists_unreachable_ogc_failures_only(
        self, inner_output: str
    ) -> None:
        summary = inner_output.split("-gated FAILURE(S)", 1)[1]
        summary = summary.split("short test summary info", 1)[0]
        assert "test_ogc_noaa_down_fails" in summary
        assert "test_ogc_both_fails" in summary
        assert "test_ogc_usgs_up_fails" not in summary
        assert "test_ogc_noaa_down_passes" not in summary

    def test_both_families_down_lists_both_lines(self, inner_output: str) -> None:
        summary = inner_output.split("-gated FAILURE(S)", 1)[1]
        entry = summary.split("test_esri_and_ogc_down_fails", 1)[1]
        entry = entry.split("test_", 1)[0]
        assert "roots-geospatial-esri-1: UNREACHABLE" in entry
        assert "roots-geospatial-ogc-noaa: UNREACHABLE" in entry

    def test_summary_omits_failure_that_passed_on_rerun(
        self, inner_output: str
    ) -> None:
        assert _outcome(inner_output, "test_server_1_down_passes_on_rerun") == (
            "PASSED"
        )
        summary = inner_output.split("-gated FAILURE(S)", 1)[1]
        summary = summary.split("short test summary info", 1)[0]
        assert "test_server_1_down_passes_on_rerun" not in summary


class _StatusHandler(BaseHTTPRequestHandler):
    """Answers ``/<status>?f=json`` with that HTTP status."""

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        self.send_response(int(self.path.lstrip("/").split("?", 1)[0]))
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture(scope="module")
def status_server() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _StatusHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _closed_port_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/200"


def _run_probe(
    endpoint: str | None,
    script: str = _upstream_probe._ESRI_PROBE_SCRIPT,
    env_var: str = "ROOTS_ESRI_SERVICES_ENDPOINT",
) -> str:
    # Drop proxy vars so urllib talks to the loopback server directly.
    env = {
        k: v
        for k, v in os.environ.items()
        if k != env_var and not k.lower().endswith("_proxy")
    }
    if endpoint is not None:
        env[env_var] = endpoint
    result = subprocess.run(  # noqa: S603 - fixed argv, sys.executable
        [sys.executable, "-I", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result.stdout.strip()


class TestProbeClassification:
    @pytest.mark.parametrize(
        ("status", "verdict"),
        [(200, "REACHABLE"), (404, "REACHABLE"), (503, "UNREACHABLE")],
    )
    def test_http_status(self, status_server: str, status: int, verdict: str) -> None:
        line = _run_probe(f"{status_server}/{status}")
        assert line.split(" ", 1)[0] == verdict
        assert f"HTTP {status}" in line

    def test_connection_refused_is_unreachable(self) -> None:
        assert _run_probe(_closed_port_url()).startswith("UNREACHABLE ")

    def test_missing_endpoint_is_not_a_verdict(self) -> None:
        line = _run_probe(None)
        assert line == "no ROOTS_ESRI_SERVICES_ENDPOINT in pod env"
        assert "REACHABLE" not in line


class TestOgcProbeClassification:
    """The OGC probe reads ``ROOTS_OGC_WFS_URL`` and asks for WFS capabilities."""

    @staticmethod
    def _run(endpoint: str | None) -> str:
        return _run_probe(
            endpoint, _upstream_probe._OGC_PROBE_SCRIPT, "ROOTS_OGC_WFS_URL"
        )

    @pytest.mark.parametrize(
        ("status", "verdict"),
        [
            (200, "REACHABLE"),
            (400, "UNREACHABLE"),
            (404, "UNREACHABLE"),
            (503, "UNREACHABLE"),
        ],
    )
    def test_http_status(self, status_server: str, status: int, verdict: str) -> None:
        line = self._run(f"{status_server}/{status}")
        assert line.split(" ", 1)[0] == verdict
        assert f"HTTP {status}" in line

    def test_url_that_already_has_a_query_is_still_probed(
        self, status_server: str
    ) -> None:
        line = self._run(f"{status_server}/503?map=wfs")
        assert line.split(" ", 1)[0] == "UNREACHABLE"

    def test_connection_refused_is_unreachable(self) -> None:
        assert self._run(_closed_port_url()).startswith("UNREACHABLE ")

    def test_missing_endpoint_is_not_a_verdict(self) -> None:
        line = self._run(None)
        assert line == "no ROOTS_OGC_WFS_URL in pod env"
        assert "REACHABLE" not in line


class TestProbeCache:
    def test_a_verdict_is_reused_within_the_ttl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[list[str]] = []

        def fake_run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess:
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "REACHABLE x (HTTP 200)", "")

        monkeypatch.setattr(_upstream_probe.shutil, "which", lambda _n: "/bin/kubectl")
        monkeypatch.setattr(_upstream_probe.subprocess, "run", fake_run)
        monkeypatch.setattr(_upstream_probe, "_cache", {})
        first = _upstream_probe._probe(
            "roots-geospatial-ogc-noaa", _upstream_probe._OGC_PROBE_SCRIPT
        )
        second = _upstream_probe._probe(
            "roots-geospatial-ogc-noaa", _upstream_probe._OGC_PROBE_SCRIPT
        )
        assert first == second
        assert len(calls) == 1
        assert "ROOTS_OGC_WFS_URL" in calls[0][-1]
        assert "deploy/fangorn-roots-geospatial-ogc-noaa" in calls[0]

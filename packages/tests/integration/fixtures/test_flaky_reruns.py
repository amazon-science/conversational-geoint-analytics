"""Static tests for ``keep_flaky_filters`` in ``fixtures/_reruns.py``.

Each test runs a real inner pytest session with the verify job's rerun flags
(``--reruns 1 --only-rerun <transport errors>``) and asserts which tests rerun.
No cluster, no network.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.static

_INTEGRATION_DIR = Path(__file__).resolve().parent.parent
_ONLY_RERUN = "ConnectTimeout|ConnectError|RemoteProtocolError|ReadError"

_CONFTEST = """
from fixtures._reruns import keep_flaky_filters


def pytest_collection_modifyitems(items):
    keep_flaky_filters(items)
"""

_TESTS = """
import pytest

_CALLS = {}


def _fail_first_time(name, exc):
    _CALLS[name] = _CALLS.get(name, 0) + 1
    if _CALLS[name] == 1:
        raise exc


@pytest.mark.flaky(reruns=2)
def test_marked_assertion():
    _fail_first_time("marked_assertion", AssertionError("scheduler not fired"))


@pytest.mark.flaky(reruns=2)
class TestMarkedClass:
    def test_class_assertion(self):
        _fail_first_time("class_assertion", AssertionError("slow LLM"))


@pytest.mark.flaky(reruns=2, only_rerun="ConnectError")
def test_marked_own_filter():
    _fail_first_time("own_filter", AssertionError("must not rerun"))


def test_unmarked_assertion():
    _fail_first_time("unmarked_assertion", AssertionError("real bug"))


class ConnectError(Exception):
    pass


def test_unmarked_transport():
    _fail_first_time("unmarked_transport", ConnectError("blip"))
"""


@pytest.fixture(scope="module")
def inner_output(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Run a throwaway suite that exercises every rerun case, once per module."""
    suite = tmp_path_factory.mktemp("flaky_reruns")
    (suite / "conftest.py").write_text(_CONFTEST)
    (suite / "test_inner.py").write_text(_TESTS)
    return _run(suite)


def _run(suite: Path) -> str:
    env = {**os.environ, "PYTHONPATH": str(_INTEGRATION_DIR)}
    result = subprocess.run(  # noqa: S603 - fixed argv, sys.executable
        [
            sys.executable,
            "-m",
            "pytest",
            str(suite),
            "-p",
            "no:cacheprovider",
            "-rA",
            "--reruns",
            "1",
            "--only-rerun",
            _ONLY_RERUN,
        ],
        cwd=suite,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout


def _outcome(output: str, name: str) -> str:
    for line in output.splitlines():
        if line.endswith(name) or f"{name} " in line:
            head = line.split(" ", 1)[0]
            if head in {"PASSED", "FAILED"}:
                return head
    raise AssertionError(f"no outcome for {name} in:\n{output}")


class TestKeepFlakyFilters:
    def test_flaky_marker_reruns_on_assertion(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_marked_assertion") == "PASSED"

    def test_class_flaky_marker_reruns_on_assertion(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_class_assertion") == "PASSED"

    def test_marker_own_only_rerun_is_kept(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_marked_own_filter") == "FAILED"

    def test_unmarked_assertion_fails_first_time(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_unmarked_assertion") == "FAILED"

    def test_unmarked_transport_error_reruns(self, inner_output: str) -> None:
        assert _outcome(inner_output, "test_unmarked_transport") == "PASSED"

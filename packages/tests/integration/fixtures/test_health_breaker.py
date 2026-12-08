"""Unit tests for ``probe_once_per_session`` in ``fixtures/_health.py``.

Pure unit tests — no cluster, no network. They guard the circuit breaker that
stops every ``require_*`` gate from re-waiting a full retry budget on a
service that already failed one: a single Warden outage used to cost ~55s per
Warden test and time the components leg out at 45 minutes.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fixtures import _health
from fixtures._health import probe_once_per_session

pytestmark = pytest.mark.static


@pytest.fixture(autouse=True)
def _fresh_breaker() -> Iterator[None]:
    """Isolate each test from the process-wide failure memory."""
    _health._UNREACHABLE.clear()
    yield
    _health._UNREACHABLE.clear()


class _CountingProbe:
    """Probe stand-in returning scripted results and counting calls."""

    def __init__(self, results: list[tuple[bool, str]]) -> None:
        self._results = list(results)
        self.calls = 0

    async def __call__(self) -> tuple[bool, str]:
        result = self._results[self.calls]
        self.calls += 1
        return result


class TestProbeOncePerSession:
    """A failed probe is remembered; a healthy one is not."""

    @pytest.mark.asyncio
    async def test_failure_is_not_reprobed(self) -> None:
        probe = _CountingProbe([(False, "Warden: timeout")])

        first = await probe_once_per_session("warden", probe)
        second = await probe_once_per_session("warden", probe)

        assert first == (False, "Warden: timeout")
        assert second[0] is False
        assert "Warden: timeout" in second[1]
        assert "not re-probed" in second[1]
        assert probe.calls == 1

    @pytest.mark.asyncio
    async def test_healthy_result_is_reprobed(self) -> None:
        # Only failures are cached, so a service that goes down mid-run is
        # still caught by the next gate.
        probe = _CountingProbe([(True, "ok"), (False, "Warden: timeout")])

        assert await probe_once_per_session("warden", probe) == (True, "ok")
        assert await probe_once_per_session("warden", probe) == (
            False,
            "Warden: timeout",
        )
        assert probe.calls == 2

    @pytest.mark.asyncio
    async def test_failures_are_tracked_per_key(self) -> None:
        down = _CountingProbe([(False, "Xylem: timeout")])
        up = _CountingProbe([(True, "ok")])

        await probe_once_per_session("xylem", down)

        assert await probe_once_per_session("entmoot", up) == (True, "ok")
        assert up.calls == 1

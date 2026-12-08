"""Static checks for the nightly repeated-call test's pass/fail arithmetic.

The test itself only runs on integ at night, so the per-mode threshold is
pinned here, in unit CI, over canned runs.
"""

from __future__ import annotations

import pytest
from capabilities.mlops.test_repeated_invocation import (
    CALLS_PER_MODE,
    MIN_SUCCESS_RATE,
    Failure,
    ServedMode,
    _report,
)

pytestmark = pytest.mark.static

MODES = [
    ServedMode(mode=name, tool="t", arguments={}, is_correct=lambda _: True)
    for name in ("trained model", "model + input prep", "code only")
]
LATENCIES = [100.0] * CALLS_PER_MODE


def _failures(mode: str, count: int, cause: str = "CAPABILITY_MODEL_ERROR"):
    return [
        Failure(mode=mode, call=i, call_ms=100, cause=cause, detail="")
        for i in range(count)
    ]


def _below(report: dict) -> list[str]:
    return [
        name
        for name, mode in report["modes"].items()
        if mode["success_rate"] < MIN_SUCCESS_RATE
    ]


class TestPerModeThreshold:
    @pytest.mark.parametrize(("failed", "passes"), [(2, True), (3, False), (6, False)])
    def test_one_mode_is_judged_on_its_own_calls(self, failed: int, passes: bool):
        report = _report(
            MODES,
            [
                (LATENCIES, _failures("trained model", failed)),
                (LATENCIES, []),
                (LATENCIES, []),
            ],
        )

        assert _below(report) == ([] if passes else ["trained model"])

    def test_pooled_rate_is_reported_but_hides_a_failing_mode(self):
        report = _report(
            MODES,
            [
                (LATENCIES, _failures("trained model", 6)),
                (LATENCIES, []),
                (LATENCIES, []),
            ],
        )

        assert report["pooled_success_rate"] == pytest.approx(0.99)
        assert _below(report) == ["trained model"]

    def test_calls_not_made_count_as_failures(self):
        attempted = LATENCIES[:10]
        stopped = _failures("code only", 10) + _failures(
            "code only", CALLS_PER_MODE - 10, cause="NOT_ATTEMPTED"
        )

        report = _report(
            MODES, [(LATENCIES, []), (LATENCIES, []), (attempted, stopped)]
        )

        code_only = report["modes"]["code only"]
        assert code_only["attempted"] == 10
        assert code_only["success_rate"] == 0.0
        assert code_only["causes"] == {
            "CAPABILITY_MODEL_ERROR": 10,
            "NOT_ATTEMPTED": CALLS_PER_MODE - 10,
        }

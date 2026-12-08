"""Tests for scenario-level concurrency in run_eval and the --concurrency flag."""

from __future__ import annotations

import asyncio
import random
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from packages.tests.eval.harness.cli import _resolve_concurrency
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import run_eval
from packages.tests.eval.harness.scenarios import EvalScenario


@pytest.fixture(autouse=True)
def no_server_registry():
    """Keep run_eval off the network: no registered-server fetch in unit tests."""
    with patch(
        "packages.tests.eval.harness.runner._fetch_known_servers",
        AsyncMock(return_value=None),
    ):
        yield


@pytest.fixture
def scenarios():
    yield [
        EvalScenario(id=f"s{i}", name=f"n{i}", query=f"q{i}", category="c")
        for i in range(6)
    ]


class _FakeLive:
    """Stands in for _evaluate_scenario_live; tracks in-flight count."""

    def __init__(self, *, delays: dict[tuple[str, int], float] | None = None):
        self.delays = delays or {}
        self.in_flight = 0
        self.max_in_flight = 0
        self.started: list[tuple[str, int]] = []

    async def __call__(self, **kw) -> EvalResult:
        key = (kw["scenario"].id, kw["run_index"])
        self.started.append(key)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delays.get(key, 0.001))
        finally:
            self.in_flight -= 1
        kw["cleanup_agent_ids"].add("eval-agent")
        return EvalResult(
            scenario_id=kw["scenario"].id,
            model_id="m",
            run_index=kw["run_index"],
            agent_id="eval-agent",
        )


async def _run(scenarios, fake, *, runs=1, concurrency=1, verbose=False):
    with (
        patch(
            "packages.tests.eval.harness.runner.get_auth_token",
            AsyncMock(return_value="tok"),
        ),
        patch("packages.tests.eval.harness.runner._evaluate_scenario_live", fake),
        patch("packages.tests.eval.harness.runner.save_run", MagicMock()),
        patch(
            "packages.tests.eval.harness.runner._fetch_known_servers",
            AsyncMock(return_value=None),
        ),
    ):
        return await run_eval(
            scenarios=scenarios,
            model_name="sonnet-4.6",
            dataset_name="d",
            runs=runs,
            live=True,
            judges=None,
            verbose=verbose,
            concurrency=concurrency,
        )


class TestOrderingAndBounds:
    @pytest.mark.asyncio
    async def test_results_keep_sequential_order_when_completion_is_shuffled(
        self, scenarios
    ):
        rng = random.Random(7)
        delays = {
            (s.id, r): rng.uniform(0.001, 0.03) for s in scenarios for r in (0, 1)
        }
        run = await _run(scenarios, _FakeLive(delays=delays), runs=2, concurrency=4)

        expected = [(s.id, r) for s in scenarios for r in (0, 1)]
        assert [(r.scenario_id, r.run_index) for r in run.results] == expected

    @pytest.mark.asyncio
    async def test_in_flight_never_exceeds_concurrency(self, scenarios):
        fake = _FakeLive(delays={(s.id, 0): 0.02 for s in scenarios})
        await _run(scenarios, fake, concurrency=3)

        assert fake.max_in_flight == 3

    @pytest.mark.asyncio
    async def test_concurrency_one_is_strictly_sequential(self, scenarios):
        fake = _FakeLive()
        run = await _run(scenarios, fake, runs=2, concurrency=1)

        expected = [(s.id, r) for s in scenarios for r in (0, 1)]
        assert fake.max_in_flight == 1
        assert fake.started == expected
        assert [(r.scenario_id, r.run_index) for r in run.results] == expected
        assert run.config["concurrency"] == 1

    @pytest.mark.asyncio
    async def test_invalid_concurrency_rejected(self, scenarios):
        with pytest.raises(ValueError):
            await _run(scenarios, _FakeLive(), concurrency=0)

    @pytest.mark.asyncio
    async def test_first_failure_propagates_unwrapped(self, scenarios):
        async def boom(**kw):
            if kw["scenario"].id == "s2":
                raise RuntimeError("judge exploded")
            await asyncio.sleep(0.01)
            return EvalResult(scenario_id=kw["scenario"].id, model_id="m")

        with pytest.raises(RuntimeError, match="judge exploded"):
            await _run(scenarios, AsyncMock(side_effect=boom), concurrency=3)


class TestOutput:
    @pytest.mark.asyncio
    async def test_blocks_never_interleave(self, scenarios, capsys):
        # Longer delay for earlier scenarios forces out-of-order completion.
        delays = {(s.id, 0): 0.03 - i * 0.004 for i, s in enumerate(scenarios)}
        await _run(scenarios, _FakeLive(delays=delays), concurrency=6, verbose=True)

        lines = [
            line
            for line in capsys.readouterr().out.splitlines()
            if line.startswith("  -> ") or line.startswith("     [")
        ]
        # Every header is immediately followed by its own result line.
        assert len(lines) == 2 * len(scenarios)
        for header, status in zip(lines[::2], lines[1::2], strict=True):
            assert re.match(r"  -> s\d+: ", header)
            assert status.startswith("     [")

    @pytest.mark.asyncio
    async def test_sequential_streams_header_before_execution(self, scenarios, capsys):
        seen_before_execution: list[str] = []

        async def fake(**kw):
            seen_before_execution.append(capsys.readouterr().out)
            return EvalResult(scenario_id=kw["scenario"].id, model_id="m")

        await _run(scenarios[:1], AsyncMock(side_effect=fake), verbose=True)

        assert "-> s0: q0" in seen_before_execution[0]


class TestAgentCleanup:
    @pytest.mark.asyncio
    async def test_cleanup_once_after_all_scenario_runs(self, scenarios):
        fake = _FakeLive()
        cleanup = AsyncMock()
        with (
            patch(
                "packages.tests.eval.harness.runner.get_auth_token",
                AsyncMock(return_value="tok"),
            ),
            patch("packages.tests.eval.harness.runner._evaluate_scenario_live", fake),
            patch("packages.tests.eval.harness.runner.cleanup_eval_agents", cleanup),
            patch("packages.tests.eval.harness.runner.save_run", MagicMock()),
            patch(
                "packages.tests.eval.harness.runner._fetch_known_servers",
                AsyncMock(return_value=None),
            ),
        ):
            await run_eval(
                scenarios=scenarios,
                model_name="sonnet-4.6",
                dataset_name="d",
                runs=2,
                live=True,
                judges=None,
                cleanup_agents_on_completion=True,
                concurrency=4,
            )

        assert len(fake.started) == 12
        cleanup.assert_awaited_once()
        assert cleanup.await_args.kwargs["agent_ids"] == {"eval-agent"}


class TestJudgePrewarm:
    @pytest.mark.asyncio
    async def test_judge_client_built_once_before_fan_out(self, scenarios):
        judge = MagicMock()
        judge.score = AsyncMock(
            return_value=MagicMock(overall=4.0, usage_rollups=[], passed=True)
        )
        calls: list[str] = []
        judge._get_client = MagicMock(side_effect=lambda: calls.append("client"))
        with (
            patch(
                "packages.tests.eval.harness.runner.get_auth_token",
                AsyncMock(return_value="tok"),
            ),
            patch(
                "packages.tests.eval.harness.runner._evaluate_scenario_live",
                _FakeLive(),
            ),
            patch("packages.tests.eval.harness.runner.save_run", MagicMock()),
            patch(
                "packages.tests.eval.harness.runner._fetch_known_servers",
                AsyncMock(return_value=None),
            ),
        ):
            await run_eval(
                scenarios=scenarios,
                model_name="sonnet-4.6",
                dataset_name="d",
                live=True,
                judges=[judge],
                concurrency=3,
            )

        assert calls == ["client"]


class TestResolveConcurrency:
    def test_flag_wins_over_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_CONCURRENCY", "8")
        assert _resolve_concurrency(2) == 2

    def test_env_used_when_flag_absent(self, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_CONCURRENCY", "5")
        assert _resolve_concurrency(None) == 5

    def test_defaults_to_one(self, monkeypatch):
        monkeypatch.delenv("FANGORN_EVAL_CONCURRENCY", raising=False)
        assert _resolve_concurrency(None) == 1

    @pytest.mark.parametrize("bad", [0, -1])
    def test_rejects_flag_below_one(self, bad):
        with pytest.raises(SystemExit):
            _resolve_concurrency(bad)

    def test_rejects_non_integer_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_CONCURRENCY", "lots")
        with pytest.raises(SystemExit):
            _resolve_concurrency(None)

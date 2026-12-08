"""Tests for seeded and multi-turn live eval scenarios."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import _evaluate_scenario_live, run_eval
from packages.tests.eval.harness.scenarios.loader import load_dataset
from packages.tests.eval.harness.scenarios.models import EvalScenario

DATASETS_DIR = Path(__file__).parents[2] / "datasets"


@pytest.fixture(autouse=True)
def no_server_registry():
    """Keep run_eval off the network: no registered-server fetch in unit tests."""
    with patch(
        "packages.tests.eval.harness.runner._fetch_known_servers",
        AsyncMock(return_value=None),
    ):
        yield


def _client_context() -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


def _execution_result(answer: str, *, usage: dict | None = None) -> dict:
    return {
        "answer": answer,
        "tool_calls": [{"name": f"tool-{answer}"}],
        "usage": usage or {},
        "status": "completed",
        "execution_id": f"exec-{answer}",
        "error": None,
    }


@pytest.mark.asyncio
async def test_multiturn_live_scenario_replays_accumulated_history():
    scenario = EvalScenario(
        id="multi",
        name="Multi",
        query="unused fallback",
        turns=["first question", "follow up"],
    )
    run_execution = AsyncMock(
        side_effect=[
            _execution_result(
                "first answer", usage={"inputTokens": 3, "outputTokens": 2}
            ),
            _execution_result(
                "final answer", usage={"inputTokens": 5, "outputTokens": 7}
            ),
        ]
    )

    with (
        patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=_client_context(),
        ),
        patch("packages.tests.eval.harness.runner._run_execution", run_execution),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-model"),
        ),
        patch("packages.tests.eval.harness.runner._cleanup_seed", AsyncMock()),
    ):
        result = await _evaluate_scenario_live(
            scenario=scenario,
            model_id="model-id",
            canonical_model="model-name",
            run_index=0,
            token="token",
        )

    first_messages = run_execution.await_args_list[0].kwargs["messages"]
    second_messages = run_execution.await_args_list[1].kwargs["messages"]
    assert first_messages == [{"role": "user", "content": "first question"}]
    assert second_messages == [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "follow up"},
    ]
    assert result.answer == "final answer"
    assert result.tool_names == ["tool-first answer", "tool-final answer"]
    assert result.input_tokens == 8
    assert result.output_tokens == 9
    assert result.trace_id == "exec-final answer"
    assert run_execution.await_args_list[0].kwargs["agent_id"] == "eval-chat-model"
    assert result.agent_id == "eval-chat-model"


@pytest.mark.asyncio
async def test_seeded_live_scenario_injects_dataset_id_and_cleans_up():
    scenario = EvalScenario(
        id="seeded",
        name="Seeded",
        query="Analyze {dataset_id}",
        metadata={
            "seed": {
                "fixture": "ais_ports",
                "dataset_id_prefix": "synthetic-ais",
                "title": "Synthetic AIS",
            }
        },
    )
    run_execution = AsyncMock(return_value=_execution_result("done"))
    seed_dataset = AsyncMock()
    delete_dataset = AsyncMock()
    uuid_value = MagicMock(hex="1234567890abcdef")

    with (
        patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=_client_context(),
        ),
        patch("packages.tests.eval.harness.runner._run_execution", run_execution),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-model"),
        ),
        patch("packages.tests.eval.harness.runner.uuid.uuid4", return_value=uuid_value),
        patch(
            "packages.tests.eval.harness.seed_fixtures.build_fixture",
            return_value=[{"LAT": 1.0, "LON": 2.0}],
        ),
        patch("packages.tests.eval.harness.seed_fixtures.seed_dataset", seed_dataset),
        patch(
            "packages.tests.eval.harness.seed_fixtures.delete_dataset", delete_dataset
        ),
    ):
        result = await _evaluate_scenario_live(
            scenario=scenario,
            model_id="model-id",
            canonical_model="model-name",
            run_index=0,
            token="token",
        )

    dataset_id = "synthetic-ais-12345678"
    seed_dataset.assert_awaited_once()
    assert seed_dataset.await_args.kwargs["dataset_id"] == dataset_id
    assert seed_dataset.await_args.kwargs["rows"] == [{"LAT": 1.0, "LON": 2.0}]
    delete_dataset.assert_awaited_once()
    assert delete_dataset.await_args.args[-1] == dataset_id
    assert run_execution.await_args.kwargs["messages"] == [
        {"role": "user", "content": f"Analyze {dataset_id}"}
    ]
    assert result.answer == "done"
    assert result.agent_id == "eval-chat-model"


@pytest.mark.asyncio
async def test_multi_dataset_seed_injects_named_placeholders_and_cleans_up_all():
    scenario = EvalScenario(
        id="pair",
        name="Pair",
        query="unused fallback",
        turns=["compare {northern} and {southern}"],
        metadata={
            "seed": [
                {
                    "name": "northern",
                    "fixture": "weather_northern",
                    "dataset_id_prefix": "north",
                    "title": "N",
                },
                {
                    "name": "southern",
                    "fixture": "weather_southern",
                    "dataset_id_prefix": "south",
                    "title": "S",
                },
            ]
        },
    )
    run_execution = AsyncMock(return_value=_execution_result("done"))
    seed_dataset = AsyncMock()
    delete_dataset = AsyncMock()

    with (
        patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=_client_context(),
        ),
        patch("packages.tests.eval.harness.runner._run_execution", run_execution),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-model"),
        ),
        patch(
            "packages.tests.eval.harness.runner.uuid.uuid4",
            side_effect=[MagicMock(hex="aaaaaaaa0000"), MagicMock(hex="bbbbbbbb1111")],
        ),
        patch(
            "packages.tests.eval.harness.seed_fixtures.build_fixture",
            return_value=[{"temperature_c": 1.0}],
        ),
        patch("packages.tests.eval.harness.seed_fixtures.seed_dataset", seed_dataset),
        patch(
            "packages.tests.eval.harness.seed_fixtures.delete_dataset", delete_dataset
        ),
    ):
        result = await _evaluate_scenario_live(
            scenario=scenario,
            model_id="model-id",
            canonical_model="model-name",
            run_index=0,
            token="token",
        )

    # Both datasets seeded, each with its own uuid-suffixed id.
    assert seed_dataset.await_count == 2
    seeded_ids = [call.kwargs["dataset_id"] for call in seed_dataset.await_args_list]
    assert seeded_ids == ["north-aaaaaaaa", "south-bbbbbbbb"]
    # Both named placeholders injected into the turn.
    assert run_execution.await_args.kwargs["messages"] == [
        {"role": "user", "content": "compare north-aaaaaaaa and south-bbbbbbbb"}
    ]
    # Both cleaned up.
    assert delete_dataset.await_count == 2
    assert {call.args[-1] for call in delete_dataset.await_args_list} == set(seeded_ids)
    assert result.answer == "done"


@pytest.mark.asyncio
async def test_seed_dimensions_are_forwarded_to_seed_dataset():
    scenario = EvalScenario(
        id="dev",
        name="Dev",
        query="Analyze {dataset_id}",
        metadata={
            "seed": {
                "fixture": "ais_deviations",
                "dataset_id_prefix": "synthetic-ais-deviations",
                "title": "AIS",
                "dimensions": {
                    "spatial": {
                        "crs": "EPSG:4326",
                        "latitude_column": "y",
                        "longitude_column": "x",
                    }
                },
            }
        },
    )
    seed_dataset = AsyncMock()

    with (
        patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=_client_context(),
        ),
        patch(
            "packages.tests.eval.harness.runner._run_execution",
            AsyncMock(return_value=_execution_result("done")),
        ),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-model"),
        ),
        patch(
            "packages.tests.eval.harness.runner.uuid.uuid4",
            return_value=MagicMock(hex="1234567890abcdef"),
        ),
        patch(
            "packages.tests.eval.harness.seed_fixtures.build_fixture",
            return_value=[{"y": 1.0, "x": 2.0}],
        ),
        patch("packages.tests.eval.harness.seed_fixtures.seed_dataset", seed_dataset),
        patch("packages.tests.eval.harness.runner._cleanup_seed", AsyncMock()),
    ):
        await _evaluate_scenario_live(
            scenario=scenario,
            model_id="model-id",
            canonical_model="model-name",
            run_index=0,
            token="token",
        )

    seed_dataset.assert_awaited_once()
    assert seed_dataset.await_args.kwargs["dimensions"] == {
        "spatial": {
            "crs": "EPSG:4326",
            "latitude_column": "y",
            "longitude_column": "x",
        }
    }


@pytest.mark.asyncio
async def test_live_run_refreshes_auth_per_execution():
    scenarios = [
        EvalScenario(id="s1", name="One", query="q1"),
        EvalScenario(id="s2", name="Two", query="q2"),
    ]
    auth = AsyncMock(return_value="token")
    scenario_eval = AsyncMock(
        side_effect=lambda **kwargs: EvalResult(
            scenario_id=kwargs["scenario"].id,
            model_id=kwargs["model_id"],
        )
    )

    with (
        patch("packages.tests.eval.harness.runner.get_auth_token", auth),
        patch(
            "packages.tests.eval.harness.runner._evaluate_scenario_live", scenario_eval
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
            dataset_name="golden",
            runs=2,
            live=True,
            judges=None,
        )

    assert auth.await_count == 4
    assert scenario_eval.await_count == 4


async def _evaluate_with_executions(
    scenario: EvalScenario, executions: list[dict]
) -> tuple[EvalResult, AsyncMock]:
    run_execution = AsyncMock(side_effect=executions)
    with (
        patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=_client_context(),
        ),
        patch("packages.tests.eval.harness.runner._run_execution", run_execution),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-model"),
        ),
        patch("packages.tests.eval.harness.runner._cleanup_seed", AsyncMock()),
    ):
        result = await _evaluate_scenario_live(
            scenario=scenario,
            model_id="model-id",
            canonical_model="model-name",
            run_index=0,
            token="token",
        )
    return result, run_execution


class TestLiveRunnerTimedOut:
    @pytest.mark.asyncio
    async def test_completed_run_is_not_timed_out(self):
        scenario = EvalScenario(
            id="multi", name="Multi", query="unused", turns=["first", "second"]
        )

        result, _ = await _evaluate_with_executions(
            scenario, [_execution_result("one"), _execution_result("two")]
        )

        assert result.timed_out is False
        assert result.errors == []

    @pytest.mark.asyncio
    async def test_execution_cut_off_by_the_deadline_is_timed_out(self):
        scenario = EvalScenario(
            id="multi", name="Multi", query="unused", turns=["first", "second"]
        )
        timed_out_turn = {
            **_execution_result("partial"),
            "status": "timeout",
            "error": "Timeout after 300.0s",
        }

        result, run_execution = await _evaluate_with_executions(
            scenario, [timed_out_turn, _execution_result("never reached")]
        )

        assert run_execution.await_count == 1
        assert result.timed_out is True
        assert result.errors == ["Timeout after 300.0s"]

    @pytest.mark.asyncio
    async def test_failed_execution_is_not_timed_out(self):
        scenario = EvalScenario(id="single", name="Single", query="q")
        failed_turn = {
            **_execution_result("partial"),
            "status": "failed",
            "error": "boom",
        }

        result, _ = await _evaluate_with_executions(scenario, [failed_turn])

        assert result.timed_out is False

    def test_persisted_result_without_the_field_loads_as_not_timed_out(self):
        result = EvalResult.model_validate({"scenario_id": "s", "model_id": "m"})

        assert result.timed_out is False


@pytest.mark.asyncio
async def test_workspace_skill_seed_injects_skill_name_and_cleans_up():
    scenario = EvalScenario(
        id="skill",
        name="Skill",
        query="Use the {skill_name} skill",
        metadata={
            "seed": {
                "kind": "workspace_skill",
                "skill_name_prefix": "eval-loiter",
                "description": "Loitering check.",
                "instructions": "Say LOITER-CHECK-OK.",
            }
        },
    )
    run_execution = AsyncMock(return_value=_execution_result("done"))
    seed_skill = AsyncMock()
    delete_skill = AsyncMock()
    seed_dataset = AsyncMock()
    uuid_value = MagicMock(hex="1234567890abcdef")

    with (
        patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=_client_context(),
        ),
        patch("packages.tests.eval.harness.runner._run_execution", run_execution),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-model"),
        ),
        patch("packages.tests.eval.harness.runner.uuid.uuid4", return_value=uuid_value),
        patch(
            "packages.tests.eval.harness.seed_fixtures.seed_workspace_skill",
            seed_skill,
        ),
        patch(
            "packages.tests.eval.harness.seed_fixtures.delete_workspace_skill",
            delete_skill,
        ),
        patch("packages.tests.eval.harness.seed_fixtures.seed_dataset", seed_dataset),
    ):
        await _evaluate_scenario_live(
            scenario=scenario,
            model_id="model-id",
            canonical_model="model-name",
            run_index=0,
            token="token",
        )

    skill_name = "eval-loiter-12345678"
    seed_skill.assert_awaited_once()
    assert seed_skill.await_args.kwargs["name"] == skill_name
    assert seed_skill.await_args.kwargs["instructions"] == "Say LOITER-CHECK-OK."
    seed_dataset.assert_not_awaited()
    delete_skill.assert_awaited_once()
    assert delete_skill.await_args.args[-1] == skill_name
    assert run_execution.await_args.kwargs["messages"] == [
        {"role": "user", "content": f"Use the {skill_name} skill"}
    ]


class TestTheFreshnessMonitorScenario:
    """The freshness-monitor scenario names the dataset it seeds, so the agent
    watches that dataset and not whatever the workspace holds."""

    @pytest.mark.asyncio
    async def test_it_asks_about_the_dataset_it_seeds(self) -> None:
        (scenario,) = [
            scenario
            for scenario in load_dataset(
                "alerts_adversarial", datasets_dir=DATASETS_DIR
            ).scenarios
            if scenario.id == "alerts_unstable_name_breaks_transitions"
        ]
        run_execution = AsyncMock(return_value=_execution_result("done"))
        seed_dataset = AsyncMock()

        with (
            patch(
                "packages.tests.eval.harness.runner.httpx.AsyncClient",
                return_value=_client_context(),
            ),
            patch("packages.tests.eval.harness.runner._run_execution", run_execution),
            patch(
                "packages.tests.eval.harness.runner.ensure_eval_agent",
                AsyncMock(return_value="eval-chat-model"),
            ),
            patch(
                "packages.tests.eval.harness.seed_fixtures.seed_dataset", seed_dataset
            ),
            patch("packages.tests.eval.harness.runner._cleanup_seed", AsyncMock()),
        ):
            await _evaluate_scenario_live(
                scenario=scenario,
                model_id="model-id",
                canonical_model="model-name",
                run_index=0,
                token="token",
            )

        seed_dataset.assert_awaited_once()
        assert seed_dataset.await_args.kwargs["rows"]
        dataset_id = seed_dataset.await_args.kwargs["dataset_id"]
        (message,) = run_execution.await_args.kwargs["messages"]
        assert f"'{dataset_id}'" in message["content"]

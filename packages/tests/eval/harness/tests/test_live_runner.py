"""Tests for the live (entmoot API) evaluation path in runner.py.

Regression guards for two triage-blocking bugs found while baselining the
benchmark dataset:

1. The poll deadline was hardcoded to 180s — shorter than entmoot's own
   execution_timeout (1740s) — so a legitimately long multi-step agent run
   (observed: 200-365s server-side) was scored 1.0 for a *harness-side*
   timeout that fired before the agent finished. The default must track
   entmoot's execution budget.
2. Live-mode results never captured a correlation id, so a failing scenario
   could not be joined to its entmoot worker logs / spans. The execution_id
   must be recorded on result.trace_id.
"""

from __future__ import annotations

import inspect
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from packages.tests.eval.harness.config import EvalConfig
from packages.tests.eval.harness.diagnostics import (
    _COLLAPSE_OPENING_CHARS,
    detect_context_collapse,
)
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import (
    _BUILD_FOLLOW_UP,
    _BUILD_POLL_TIMEOUT,
    _evaluate_scenario_direct,
    _evaluate_scenario_live,
    _extract_answer_from_events,
    _extract_call_log_from_events,
    _run_execution,
    _wait_for_build,
    run_eval,
)
from packages.tests.eval.harness.scenarios.models import EvalScenario

_PLAIN_SCENARIO = EvalScenario(id="s1", name="n", query="q", category="c")
_BUILD_SCENARIO = EvalScenario(
    id="classify_x",
    name="n",
    query="Build a classifier for severity.",
    category="capability_build",
    ground_truth={"expected_steps": ["train", "deploy", "register"]},
)


async def _resolved_poll_timeout(
    scenario: EvalScenario, timeout: float | None = None
) -> float:
    """Run a live evaluation and return the poll deadline it hands each turn."""
    run_execution = AsyncMock(
        return_value={
            "execution_id": "e1",
            "status": "completed",
            "answer": "ok",
            "tool_calls": [],
            "usage": {},
            "error": None,
            "stop_reason": None,
        }
    )
    with (
        patch("packages.tests.eval.harness.runner._run_execution", run_execution),
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-sonnet"),
        ),
    ):
        await _evaluate_scenario_live(
            scenario=scenario,
            model_id="m",
            canonical_model="sonnet-4.6",
            run_index=0,
            token=None,
            timeout=timeout,
        )
    return run_execution.call_args.kwargs["timeout"]


@pytest.fixture(autouse=True)
def no_server_registry():
    """Keep run_eval off the network: no registered-server fetch in unit tests."""
    with patch(
        "packages.tests.eval.harness.runner._fetch_known_servers",
        AsyncMock(return_value=None),
    ):
        yield


class TestLiveRunnerTimeouts:
    """The poll deadline must not undercut entmoot's execution budget."""

    @pytest.mark.asyncio
    async def test_poll_deadline_matches_entmoot_execution_timeout(self, monkeypatch):
        """Default poll timeout tracks entmoot execution_timeout (1740s).

        A tighter harness deadline silently converts slow-but-correct runs
        into false failures.
        """
        monkeypatch.delenv("FANGORN_EVAL_POLL_TIMEOUT", raising=False)
        assert await _resolved_poll_timeout(_PLAIN_SCENARIO) >= 1740.0

    @pytest.mark.asyncio
    async def test_poll_deadline_follows_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_POLL_TIMEOUT", "120")
        assert await _resolved_poll_timeout(_PLAIN_SCENARIO) == 120.0

    @pytest.mark.asyncio
    async def test_capability_build_gets_build_deadline_by_default(self, monkeypatch):
        monkeypatch.delenv("FANGORN_EVAL_POLL_TIMEOUT", raising=False)
        assert await _resolved_poll_timeout(_BUILD_SCENARIO) == _BUILD_POLL_TIMEOUT

    @pytest.mark.asyncio
    async def test_capability_build_honours_explicit_timeout(self):
        timeout = await _resolved_poll_timeout(_BUILD_SCENARIO, timeout=600.0)
        assert timeout == 600.0

    def test_per_request_timeout_is_separate_and_short(self):
        """Each HTTP call has its own short bound, independent of the long
        overall poll deadline — so a wedged endpoint is still detected fast."""
        sig = inspect.signature(_evaluate_scenario_live)
        req_to = sig.parameters["request_timeout"].default
        assert 0 < req_to <= 120.0
        assert req_to < EvalConfig().eval_poll_timeout


def _mock_response(json_body: dict) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = json_body
    resp.raise_for_status.return_value = None
    return resp


class TestLiveRunnerTraceId:
    """Live results must carry the execution_id for triage correlation."""

    @pytest.mark.asyncio
    async def test_trace_id_is_execution_id_on_success(self):
        exec_id = "exec-abc123"
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = AsyncMock(return_value=_mock_response({"execution_id": exec_id}))
        client.get = AsyncMock(
            side_effect=[
                _mock_response({"status": "completed", "output_summary": "done"}),
                _mock_response([]),  # events
            ]
        )

        scenario = EvalScenario(
            id="s1", name="n", query="q", category="c", difficulty="easy"
        )
        with (
            patch(
                "packages.tests.eval.harness.runner.httpx.AsyncClient",
                return_value=client,
            ),
            patch(
                "packages.tests.eval.harness.runner.ensure_eval_agent",
                AsyncMock(return_value="eval-chat-sonnet"),
            ),
        ):
            result = await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
            )
        assert result.trace_id == exec_id
        assert result.agent_id == "eval-chat-sonnet"

    @pytest.mark.asyncio
    async def test_trace_id_captured_even_on_timeout(self):
        """A timed-out run must still record the execution_id so the slow
        run can be found in the worker logs — the whole point of the fix."""
        exec_id = "exec-timeout-xyz"
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = AsyncMock(return_value=_mock_response({"execution_id": exec_id}))
        # Always "running" → poll loop exhausts the (tiny) deadline.
        client.get = AsyncMock(return_value=_mock_response({"status": "running"}))

        scenario = EvalScenario(
            id="s1", name="n", query="q", category="c", difficulty="easy"
        )
        with (
            patch(
                "packages.tests.eval.harness.runner.httpx.AsyncClient",
                return_value=client,
            ),
            patch(
                "packages.tests.eval.harness.runner.ensure_eval_agent",
                AsyncMock(return_value="eval-chat-sonnet"),
            ),
        ):
            result = await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
                timeout=0.01,  # force immediate deadline
            )
        assert result.trace_id == exec_id
        assert result.agent_id == "eval-chat-sonnet"
        assert any("Timeout" in e for e in result.errors)


class TestLiveExecutionPayload:
    """Live execution payloads select models through agent ids only."""

    @pytest.mark.asyncio
    async def test_run_execution_omits_per_request_model_override(self):
        client = MagicMock()
        client.post = AsyncMock(return_value=_mock_response({"execution_id": "exec-1"}))
        client.get = AsyncMock(
            side_effect=[
                _mock_response({"status": "completed", "output_summary": "done"}),
                _mock_response([]),
            ]
        )
        messages = [{"role": "user", "content": "Hello"}]

        result = await _run_execution(
            client=client,
            entmoot_url="http://entmoot",
            headers={"Authorization": "Bearer token"},
            agent_id="eval-chat-sonnet",
            messages=messages,
            timeout=1.0,
        )

        assert result["execution_id"] == "exec-1"
        payload = client.post.await_args.kwargs["json"]
        assert payload["params"] == {
            "type": "agent",
            "agent_id": "eval-chat-sonnet",
            "messages": messages,
        }
        assert "model_id" not in payload["params"]


class TestLiveRunnerTokenRefresh:
    """The auth token must be refreshed per scenario, not fetched once.

    A single token fetched at the top of the run expires mid-run on long jobs
    (--runs 3 over ~1h exceeds the Keycloak/Cognito access-token TTL). The
    late scenarios then 403 and score as empty 1.0 answers — a harness
    artifact that silently contaminates the aggregate. Re-fetching each
    scenario keeps every execution authenticated.
    """

    @pytest.mark.asyncio
    async def test_token_refreshed_per_scenario_in_live_mode(self):
        scenarios = [
            EvalScenario(
                id="s1", name="n1", query="q1", category="c", difficulty="easy"
            ),
            EvalScenario(
                id="s2", name="n2", query="q2", category="c", difficulty="easy"
            ),
        ]

        auth = AsyncMock(return_value="tok")
        scenario_eval = AsyncMock(
            side_effect=lambda **kw: EvalResult(
                scenario_id=kw["scenario"].id, model_id="m"
            )
        )

        with (
            patch("packages.tests.eval.harness.runner.get_auth_token", auth),
            patch(
                "packages.tests.eval.harness.runner._evaluate_scenario_live",
                scenario_eval,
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
                runs=2,
                live=True,
                judges=None,
            )

        # 2 scenarios x 2 runs = 4 live executions → 4 token fetches, not 1.
        assert auth.await_count == 4
        assert scenario_eval.await_count == 4

    @pytest.mark.asyncio
    async def test_cleanup_agents_on_completion_deletes_run_scoped_agents(self):
        scenarios = [EvalScenario(id="s1", name="n1", query="q1")]
        auth = AsyncMock(side_effect=["exec-token", "cleanup-token"])
        cleanup = AsyncMock()

        async def scenario_eval(**kw):
            kw["cleanup_agent_ids"].add("eval-chat-sonnet")
            return EvalResult(
                scenario_id=kw["scenario"].id,
                model_id="m",
                agent_id="eval-chat-sonnet",
            )

        with (
            patch("packages.tests.eval.harness.runner.get_auth_token", auth),
            patch(
                "packages.tests.eval.harness.runner._evaluate_scenario_live",
                AsyncMock(side_effect=scenario_eval),
            ),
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
                runs=1,
                live=True,
                judges=None,
                cleanup_agents_on_completion=True,
            )

        assert auth.await_count == 2
        cleanup.assert_awaited_once()
        assert cleanup.await_args.kwargs["agent_ids"] == {"eval-chat-sonnet"}

    @pytest.mark.asyncio
    async def test_token_not_fetched_in_direct_mode(self):
        """Direct (no-cluster) mode never authenticates against the gateway."""
        scenarios = [
            EvalScenario(
                id="s1", name="n1", query="q1", category="c", difficulty="easy"
            ),
        ]
        auth = AsyncMock(return_value="tok")
        direct_eval = AsyncMock(return_value=EvalResult(scenario_id="s1", model_id="m"))
        with (
            patch("packages.tests.eval.harness.runner.get_auth_token", auth),
            patch(
                "packages.tests.eval.harness.runner._evaluate_scenario_direct",
                direct_eval,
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
                runs=1,
                live=False,
                judges=None,
            )
        assert auth.await_count == 0


class TestServerInventory:
    """The registered-server fetch reaches diagnostics and the saved run."""

    @pytest.mark.asyncio
    async def test_fetched_inventory_reaches_diagnostics_and_run_config(self):
        scenarios = [EvalScenario(id="s1", name="n1", query="q1")]
        diagnostics = MagicMock()
        save = MagicMock()
        with (
            patch(
                "packages.tests.eval.harness.runner.get_auth_token",
                AsyncMock(return_value="tok"),
            ),
            patch(
                "packages.tests.eval.harness.runner._evaluate_scenario_live",
                AsyncMock(return_value=EvalResult(scenario_id="s1", model_id="m")),
            ),
            patch(
                "packages.tests.eval.harness.runner._fetch_known_servers",
                AsyncMock(
                    return_value=frozenset({"roots-geospatial-esri", "fangorn-docs"})
                ),
            ),
            patch("packages.tests.eval.harness.runner.run_diagnostics", diagnostics),
            patch("packages.tests.eval.harness.runner.save_run", save),
        ):
            await run_eval(
                scenarios=scenarios,
                model_name="sonnet-4.6",
                dataset_name="d",
                runs=1,
                live=True,
                judges=None,
            )

        assert diagnostics.call_args.kwargs["known_servers"] == frozenset({
            "roots-geospatial-esri",
            "fangorn-docs",
        })
        eval_run = save.call_args.args[0]
        assert eval_run.config["registered_servers"] == [
            "fangorn-docs",
            "roots-geospatial-esri",
        ]


class TestDirectModeEvaluation:
    """Exercise the real _evaluate_scenario_direct body (not a mock).

    create_eval_agent_with_telemetry returns a 3-tuple (agent, telemetry_hook,
    toolconfig_hook); the direct path must unpack all three and wire the
    toolConfig peak telemetry onto the result. A 2-tuple unpack here raises
    "too many values to unpack" only in no-cluster mode, which the mocked
    run_eval test above cannot catch.
    """

    @pytest.mark.asyncio
    async def test_direct_mode_unpacks_three_and_wires_toolconfig(self):

        scenario = EvalScenario(
            id="s1", name="n1", query="q1", category="c", difficulty="easy"
        )

        agent = MagicMock(return_value="the answer")
        agent.event_loop_metrics = None
        telemetry_hook = MagicMock()
        telemetry_hook.total_input_tokens = 100
        telemetry_hook.total_output_tokens = 20
        telemetry_hook.all_tool_names = ["RunSQLQuery"]
        telemetry_hook.all_tool_calls = 1
        toolconfig_hook = MagicMock()
        toolconfig_hook.peak_tokens = 4321
        toolconfig_hook.peak_tool_count = 7

        factory = MagicMock(return_value=(agent, telemetry_hook, toolconfig_hook))

        trace_capture = MagicMock()
        trace_capture.get_trace_id.return_value = "trace-1"
        trace_capture.get_spans.return_value = []

        with patch(
            "packages.tests.eval.harness.runner.create_eval_agent_with_telemetry",
            factory,
        ):
            result = await _evaluate_scenario_direct(
                scenario=scenario,
                model_name="sonnet-4.6",
                canonical_model="sonnet-4.6",
                run_id="run1",
                run_index=0,
                system_prompt="",
                tools=None,
                trace_capture=trace_capture,
            )

        assert result.answer == "the answer"
        assert result.toolconfig_peak_tokens == 4321
        assert result.toolconfig_peak_tool_count == 7
        assert result.tool_names == ["RunSQLQuery"]


class TestMultiTurnReplay:
    """The multi-turn replay loop in _evaluate_scenario_live drives golden's
    ``multiturn_*`` scenarios: it must replay accumulated chat history turn by
    turn, aggregate tool calls/usage, and stop early on a failed turn.
    """

    @staticmethod
    def _exec_result(answer: str, *, status: str = "completed", tool: str = "ToolA"):
        return {
            "answer": answer,
            "tool_calls": [{"name": tool}],
            "usage": {
                "inputTokens": 100,
                "outputTokens": 10,
            },
            "status": status,
            "stop_reason": "end_turn",
            "execution_id": "exec-1",
            "error": None,
        }

    @pytest.mark.asyncio
    async def test_replays_accumulated_history_per_turn(self):
        scenario = EvalScenario(
            id="mt1",
            name="n",
            query="ignored when turns set",
            category="c",
            difficulty="easy",
            turns=["turn one", "turn two"],
        )
        run_exec = AsyncMock(
            side_effect=[
                self._exec_result("answer one", tool="ToolA"),
                self._exec_result("answer two", tool="ToolB"),
            ]
        )
        with (
            patch(
                "packages.tests.eval.harness.runner.ensure_eval_agent",
                AsyncMock(return_value="eval-chat-sonnet"),
            ),
            patch("packages.tests.eval.harness.runner._run_execution", run_exec),
            patch(
                "packages.tests.eval.harness.runner._cleanup_seed",
                AsyncMock(),
            ),
        ):
            result = await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
            )

        assert run_exec.await_count == 2
        # Turn 1 sees only its own user message.
        first_messages = run_exec.await_args_list[0].kwargs["messages"]
        assert first_messages == [{"role": "user", "content": "turn one"}]
        # Turn 2 sees turn 1's user + assistant reply, then its own user message.
        second_messages = run_exec.await_args_list[1].kwargs["messages"]
        assert second_messages == [
            {"role": "user", "content": "turn one"},
            {"role": "assistant", "content": "answer one"},
            {"role": "user", "content": "turn two"},
        ]
        # Aggregates across turns; answer is the last turn's.
        assert result.answer == "answer two"
        assert result.tool_names == ["ToolA", "ToolB"]
        assert result.input_tokens == 200

    @pytest.mark.asyncio
    async def test_stops_early_on_failed_turn(self):
        scenario = EvalScenario(
            id="mt2",
            name="n",
            query="q",
            category="c",
            difficulty="easy",
            turns=["turn one", "turn two", "turn three"],
        )
        run_exec = AsyncMock(
            side_effect=[
                self._exec_result("answer one", status="failed"),
                self._exec_result("should not run"),
            ]
        )
        with (
            patch(
                "packages.tests.eval.harness.runner.ensure_eval_agent",
                AsyncMock(return_value="eval-chat-sonnet"),
            ),
            patch("packages.tests.eval.harness.runner._run_execution", run_exec),
            patch(
                "packages.tests.eval.harness.runner._cleanup_seed",
                AsyncMock(),
            ),
        ):
            result = await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
            )

        # Loop must break after the failed first turn, not replay the rest.
        assert run_exec.await_count == 1
        assert result.answer == "answer one"


class TestTimeoutEventCapture:
    """A timed-out (still-running) execution must still fetch its events so a
    long build's partial progress can be scored, not lost as zero."""

    @pytest.mark.asyncio
    async def test_timeout_still_fetches_events(self):
        urls: list[str] = []

        def _get(url, **kw):
            urls.append(url)
            if "events" in url:
                return _mock_response([])
            return _mock_response({"status": "running"})  # never terminal

        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = AsyncMock(return_value=_mock_response({"execution_id": "e1"}))
        client.get = AsyncMock(side_effect=_get)

        scenario = EvalScenario(id="s1", name="n", query="q", category="c")
        with patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=client,
        ):
            result = await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
                timeout=0.01,  # force timeout
            )
        # events endpoint was hit despite the timeout, and the run is flagged
        assert any("events" in u for u in urls)
        assert any("Timeout" in e for e in result.errors)


class TestCapabilityBuildRecognition:
    """``ground_truth.expected_steps`` is what marks a scenario as a build."""

    def test_build_poll_budget_exceeds_the_chat_budget(self):
        assert _BUILD_POLL_TIMEOUT > EvalConfig().eval_poll_timeout

    def test_expected_steps_marks_a_build_and_selects_the_automl_scorer(self):
        from packages.tests.eval.harness.judges.automl_scorer import AutomlScorer
        from packages.tests.eval.harness.runner import (
            _is_capability_build,
            _scorers_for,
        )

        build = EvalScenario(
            id="classify_x",
            name="n",
            query="Build a classifier for severity.",
            category="capability_build",
            ground_truth={"expected_steps": ["train", "deploy", "register"]},
        )
        plain = EvalScenario(id="s1", name="n", query="hi", category="c")
        sentinel = object()

        assert _is_capability_build(build)
        assert not _is_capability_build(plain)
        assert isinstance(_scorers_for(build, [sentinel])[0], AutomlScorer)
        assert _scorers_for(plain, [sentinel]) == [sentinel]

    @pytest.mark.asyncio
    async def test_build_scenario_still_posts_an_ordinary_agent_body(self):
        """A build is a chat turn — nothing in the submission says otherwise."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = AsyncMock(return_value=_mock_response({"execution_id": "e1"}))
        client.get = AsyncMock(
            side_effect=[
                _mock_response({"status": "completed", "output_summary": "built"}),
                _mock_response([]),  # events
            ]
        )

        scenario = EvalScenario(
            id="classify_x",
            name="n",
            query="Build a classifier for severity.",
            category="capability_build",
            topology="single-ml",
            ground_truth={"expected_steps": ["train", "deploy", "register"]},
        )
        with patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=client,
        ):
            await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
            )

        body = client.post.call_args.kwargs["json"]
        assert body["params"]["type"] == "agent"
        assert body["params"]["messages"][0] == {
            "role": "user",
            "content": "Build a classifier for severity.",
        }

    @pytest.mark.asyncio
    async def test_chat_mode_still_posts_agent_body(self):
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = AsyncMock(return_value=_mock_response({"execution_id": "e1"}))
        client.get = AsyncMock(
            side_effect=[
                _mock_response({"status": "completed", "output_summary": "ok"}),
                _mock_response([]),
            ]
        )
        scenario = EvalScenario(id="s1", name="n", query="hi", category="c")
        with patch(
            "packages.tests.eval.harness.runner.httpx.AsyncClient",
            return_value=client,
        ):
            await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
            )
        body = client.post.call_args.kwargs["json"]
        assert body["params"]["type"] == "agent"
        # messages[0] is the user turn (the list is mutated post-submit to
        # append the assistant reply, so check the first entry).
        assert body["params"]["messages"][0] == {"role": "user", "content": "hi"}


def _turn(execution_id: str, answer: str, call_log: list[dict] | None = None) -> dict:
    return {
        "answer": answer,
        "tool_calls": [],
        "call_log": call_log or [],
        "usage": {},
        "status": "completed",
        "stop_reason": "end_turn",
        "execution_id": execution_id,
        "error": None,
    }


def _sdk_call(name: str, output: str, *, is_error: bool = False) -> dict:
    return {
        "name": name,
        "input": {},
        "output": output,
        "status": "error" if is_error else "complete",
        "is_error": is_error,
        "duration_ms": 1,
        "tool_id": "cedar-1",
    }


_SUBMITTED = _sdk_call(
    "entmoot-local_SubmitBuild", json.dumps({"build_id": "b-1", "status": "queued"})
)
_REFUSED = _sdk_call(
    "entmoot-local_SubmitBuild", json.dumps({"build_id": "b-0"}), is_error=True
)
_REPORTED = _sdk_call(
    "entmoot-local_GetBuildStatus",
    json.dumps({"build_id": "b-1", "status": "completed"}),
)


async def _evaluate_with(scenario: EvalScenario, run_exec: AsyncMock, wait: AsyncMock):
    with (
        patch(
            "packages.tests.eval.harness.runner.ensure_eval_agent",
            AsyncMock(return_value="eval-chat-sonnet"),
        ),
        patch("packages.tests.eval.harness.runner._run_execution", run_exec),
        patch("packages.tests.eval.harness.runner._wait_for_build", wait),
        patch("packages.tests.eval.harness.runner._cleanup_seed", AsyncMock()),
    ):
        return await _evaluate_scenario_live(
            scenario=scenario,
            model_id="m",
            canonical_model="sonnet-4.6",
            run_index=0,
            token=None,
        )


class TestCapabilityBuildFollowUp:
    """The build outlives its chat turn, so the runner waits for it and asks."""

    def test_call_log_records_take_the_tool_call_shape(self):
        events = [
            {"type": "tool_call", "tool_name": "execute_python", "tool_id": "t1"},
            {
                "type": "response_end",
                "metadata": {
                    "call_log": [
                        {
                            "id": "cedar-1",
                            "tool_name": "entmoot-local_SubmitBuild",
                            "arguments": {"spec": {}},
                            "result": '{"build_id": "b-1"}',
                            "is_error": False,
                            "duration_ms": 5,
                        },
                        {
                            "id": "cedar-2",
                            "tool_name": "roots-platform-analytics_RunSQLQuery",
                            "arguments": {},
                            "result": '{"error": "boom"}',
                            "is_error": True,
                            "duration_ms": 2,
                        },
                    ]
                },
            },
        ]

        records = _extract_call_log_from_events(events)

        assert records == [
            {
                "name": "entmoot-local_SubmitBuild",
                "input": {"spec": {}},
                "output": '{"build_id": "b-1"}',
                "status": "complete",
                "is_error": False,
                "duration_ms": 5,
                "tool_id": "cedar-1",
            },
            {
                "name": "roots-platform-analytics_RunSQLQuery",
                "input": {},
                "output": '{"error": "boom"}',
                "status": "error",
                "is_error": True,
                "duration_ms": 2,
                "tool_id": "cedar-2",
            },
        ]

    @pytest.mark.asyncio
    async def test_a_submitted_build_is_awaited_then_asked_about_on_its_session(self):
        run_exec = AsyncMock(
            side_effect=[
                _turn("exec-1", "Building it.", [_SUBMITTED]),
                _turn("exec-2", "It registered weather.", [_REPORTED]),
            ]
        )
        wait = AsyncMock(return_value="completed")

        result = await _evaluate_with(_BUILD_SCENARIO, run_exec, wait)

        assert wait.await_args.args[3] == "b-1"
        first, follow_up = (call.kwargs for call in run_exec.await_args_list)
        assert first["session_id"]
        assert follow_up["session_id"] == first["session_id"]
        assert first["parent_message_id"] is None
        assert follow_up["parent_message_id"] == "exec-1"
        assert follow_up["messages"][-1] == {
            "role": "user",
            "content": _BUILD_FOLLOW_UP,
        }
        assert result.sdk_calls == [_SUBMITTED, _REPORTED]
        assert result.answer == "It registered weather."

    @pytest.mark.parametrize("call_log", [[], [_REFUSED]], ids=["none", "refused"])
    @pytest.mark.asyncio
    async def test_no_follow_up_without_an_accepted_build(self, call_log):
        run_exec = AsyncMock(
            side_effect=[_turn("exec-1", "No model needed.", call_log)]
        )
        wait = AsyncMock(return_value="completed")

        await _evaluate_with(_BUILD_SCENARIO, run_exec, wait)

        assert run_exec.await_count == 1
        wait.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unfinished_build_is_an_error_and_is_not_asked_about(self):
        run_exec = AsyncMock(side_effect=[_turn("exec-1", "Building.", [_SUBMITTED])])
        wait = AsyncMock(return_value="timeout")

        result = await _evaluate_with(_BUILD_SCENARIO, run_exec, wait)

        assert run_exec.await_count == 1
        assert "Build b-1 did not finish: timeout" in result.errors

    @pytest.mark.asyncio
    async def test_a_plain_scenario_keeps_no_session(self):
        run_exec = AsyncMock(side_effect=[_turn("exec-1", "ok", [_SUBMITTED])])
        wait = AsyncMock(return_value="completed")

        result = await _evaluate_with(_PLAIN_SCENARIO, run_exec, wait)

        assert run_exec.await_args.kwargs["session_id"] is None
        wait.assert_not_awaited()
        assert result.sdk_calls == []

    @pytest.mark.asyncio
    async def test_a_turn_names_its_session_and_parent(self):
        client = MagicMock()
        client.post = AsyncMock(return_value=_mock_response({"execution_id": "exec-2"}))
        client.get = AsyncMock(
            side_effect=[_mock_response({"status": "completed"}), _mock_response([])]
        )

        await _run_execution(
            client=client,
            entmoot_url="http://entmoot",
            headers={},
            agent_id="eval-chat-sonnet",
            messages=[{"role": "user", "content": "Hello"}],
            timeout=1.0,
            session_id="eval-1",
            parent_message_id="exec-1",
        )

        params = client.post.await_args.kwargs["json"]["params"]
        assert params["session_id"] == "eval-1"
        assert params["parent_message_id"] == "exec-1"

    @pytest.mark.asyncio
    async def test_waiting_polls_until_the_build_ends(self, monkeypatch):
        monkeypatch.setattr(
            "packages.tests.eval.harness.runner._BUILD_STATUS_POLL_S", 0.0
        )
        client = MagicMock()
        client.get = AsyncMock(
            side_effect=[
                _mock_response({"status": "running"}),
                _mock_response({"status": "failed"}),
            ]
        )

        status = await _wait_for_build(client, "http://entmoot", {}, "b-1", 60.0)

        assert status == "failed"
        assert client.get.await_args.args[0] == (
            "http://entmoot/api/v1/executions/b-1/status"
        )

    @pytest.mark.asyncio
    async def test_waiting_stops_on_a_build_the_platform_does_not_have(self):
        missing = _mock_response({})
        missing.status_code = 404
        client = MagicMock()
        client.get = AsyncMock(return_value=missing)

        status = await _wait_for_build(client, "http://entmoot", {}, "b-1", 60.0)

        assert status == "missing"


class TestAnswerExtraction:
    """The scored answer must be the agent's FINAL assistant turn only.

    Regression for a harness false-positive: concatenating every assistant-text
    event across a multi-cycle run spliced mid-run reorientation phrases into the
    scored answer, tripping ``detect_context_collapse`` even when the true final
    answer was correct (observed on live golden runs).
    """

    def test_final_turn_only_excludes_midrun_text(self):

        # A realistic multi-cycle stream: the model reorients mid-run ("how can I
        # help") BEFORE a tool call, then produces a correct grounded final answer.
        events = [
            {"type": "content", "content": "Let me orient. How can I help "},
            {"type": "content", "content": "narrow this down..."},
            {"type": "tool_call", "tool_name": "roots-platform-analytics_RunSQLQuery"},
            {
                "type": "tool_return",
                "tool_name": "roots-platform-analytics_RunSQLQuery",
                "content": "raw rows dump that must NOT pollute the answer",
            },
            {"type": "content", "content": "Daily counts: 2024-01-01: 121, "},
            {"type": "content", "content": "2024-01-02: 99. Total 3,360 records."},
        ]
        answer = _extract_answer_from_events(events)
        # Only the post-last-tool assistant text.
        assert answer == (
            "Daily counts: 2024-01-01: 121, 2024-01-02: 99. Total 3,360 records."
        )
        # The mid-run "how can I help" is gone → no false collapse flag.
        assert detect_context_collapse(answer) == []
        # Raw tool_return content is NOT in the scored chat answer.
        assert "raw rows dump" not in answer

    def test_summary_before_closing_tool_is_kept(self):
        """A final summary that PRECEDES a closing effect tool (CreateArtifact /
        UIAction) must survive — this is the report scenario shape.

        Regression: taking only text *after the last tool* returned EMPTY here
        (the run ends on CreateArtifact with no trailing narration), which scored
        as a collapse. The pre-tool summary is the last complete block and must
        be the answer.
        """

        events = [
            {"type": "content", "content": "Let me build the report."},
            {"type": "tool_call", "tool_name": "roots-platform-analytics_RunSQLQuery"},
            {
                "type": "tool_return",
                "tool_name": "roots-platform-analytics_RunSQLQuery",
                "content": "rows",
            },
            # The real final summary, emitted BEFORE the closing CreateArtifact.
            {"type": "content", "content": "Report ready: 95 vessels, 3,360 "},
            {"type": "content", "content": "records over 34 days. Chart included."},
            {
                "type": "tool_call",
                "tool_name": "roots-platform-artifacts_CreateArtifact",
            },
            {
                "type": "tool_return",
                "tool_name": "roots-platform-artifacts_CreateArtifact",
                "content": "artifact-id-123",
            },
        ]
        answer = _extract_answer_from_events(events)
        assert answer == (
            "Report ready: 95 vessels, 3,360 records over 34 days. Chart included."
        )
        # NOT the earlier "Let me build the report." and NOT empty.
        assert "Let me build" not in answer
        assert answer  # non-empty — the collapse regression is fixed

    def test_no_assistant_text_falls_back_to_tool_returns(self):

        # A stream with NO assistant text at all — fall back to tool_return
        # content (defensive; the deterministic scorer reads tool_calls directly).
        events = [
            {"type": "tool_call", "tool_name": "roots-mlops-training_Train"},
            {
                "type": "tool_return",
                "tool_name": "roots-mlops-training_Train",
                "content": "{'status': 'complete', 'accuracy': 0.92}",
            },
        ]
        answer = _extract_answer_from_events(events)
        assert "accuracy" in answer  # tool_return fallback

    def test_genuine_final_greeting_still_flags(self):
        """A REAL collapse — the final turn itself is a persona greeting — must
        still be caught (we only removed the false positive, not the detector)."""

        events = [
            {"type": "tool_call", "tool_name": "x"},
            {"type": "tool_return", "tool_name": "x", "content": "data"},
            {
                "type": "content",
                "content": "I'm Fangorn. What would you like to explore?",
            },
        ]
        answer = _extract_answer_from_events(events)
        assert detect_context_collapse(answer) != []


class TestCollapseDetectionUsesPosition:
    """Collapse is decided by WHERE the punt appears, not by answer length.

    A length gate lets a long collapse that lists several next steps read as
    healthy — exactly the cases where the agent did the MOST work before denying
    the user said anything.
    """

    def test_long_collapse_with_a_menu_of_options_is_flagged(self):

        # Opens by denying the user's message, then pads well past 600 chars
        # with suggested next steps.
        answer = (
            "It looks like your message came through empty. What would you like "
            "to do next?\n\nA few directions:\n\n"
            "1. **Invoke the script** — run a dry-run to confirm it executes "
            "end-to-end against the live feed and returns the expected rows\n"
            "2. **Schedule it** — put it on a recurring cron, for example daily "
            "at 06:00 UTC, and wire a notification on failure\n"
            "3. **Adjust parameters** — change the magnitude threshold, the "
            "timespan, or the alert threshold to suit your monitoring needs\n"
            "4. **Show results on the map** — display the current fetch as a "
            "layer so you can inspect the spatial distribution directly\n"
            "5. **Export it** — write the current result set out as a dataset "
            "you can share with the rest of the team or feed into a report\n"
        )
        assert len(answer) > 600  # a bare length gate would ignore this
        assert detect_context_collapse(answer) != []

    def test_substantive_answer_closing_with_an_offer_is_not_flagged(self):

        answer = (
            "Daily counts for the requested window: 2024-01-01: 121, "
            "2024-01-02: 99, 2024-01-03: 143. Total 3,360 records across 34 "
            "days, with the peak on 2024-01-03. The dataset is saved as "
            "`quake_counts` and plotted on the map.\n\n"
            "What would you like to explore next?"
        )
        assert detect_context_collapse(answer) == []

    def test_short_bare_greeting_is_still_flagged(self):

        assert detect_context_collapse("I'm Fangorn. How can I help?") != []

    def test_apology_naming_the_failed_tool_is_still_flagged(self):
        """A backticked tool name in an apology is not substance — the agent
        reported nothing, it only named what it could not run."""

        answer = "I couldn't run `RunSQLQuery`. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_a_saved_dataset_id_before_the_punt_is_substance(self):
        """Reporting a result by its saved handle is a real answer, so a bare
        cedar-<id> before the offer is not a collapse."""

        answer = (
            "Saved cedar-9f3a1c7 with the daily counts. "
            "What would you like to explore next?"
        )
        assert detect_context_collapse(answer) == []

    def test_a_counted_noun_before_the_punt_is_substance(self):
        """A plain count with a noun ('95 vessels') is substance even without a
        decimal, a unit, or a backticked name."""

        answer = "Found 95 vessels in the area. What would you like to do next?"
        assert detect_context_collapse(answer) == []

    def test_a_punt_naming_only_the_error_it_hit_is_still_flagged(self):
        """A counted noun with no reporting verb ('a 500 error', 'the last 30
        days') names what failed, not a result — so it must not exempt."""

        answer = "I hit a 500 error reaching the gateway. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_apology_naming_the_failed_tool_with_a_copula_is_still_flagged(self):
        """A bare copula ('is'/'are') is not a reporting verb — a backticked tool
        name plus 'is' still names what failed, not a result."""

        answer = "I couldn't run `RunSQLQuery` — the gateway is down. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_a_punt_with_a_count_and_a_bare_copula_is_still_flagged(self):
        """A counted noun plus a bare copula reports nothing; only 'has'/'there
        are' count as substance, not any sentence that happens to contain 'is'."""

        answer = "I hit a 500 error; the service is unavailable. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_a_row_count_reported_with_a_copular_verb_is_substance(self):
        """'The dataset has 3,360 rows' / 'There are 1,204 rows' are real answers —
        the reporting verb can be copular/possessive, not just 'found'/'returned'."""

        assert (
            detect_context_collapse(
                "The `earthquakes` dataset has 3,360 rows. "
                "What would you like to explore next?"
            )
            == []
        )
        assert (
            detect_context_collapse(
                "There are 1,204 rows in that dataset. What would you like to do next?"
            )
            == []
        )

    def test_short_correct_answer_closing_with_an_offer_is_not_flagged(self):
        """The over-reporting direction: in a SHORT answer the closing offer sits
        inside the opening window, so position alone must not flag a correct
        answer.
        """

        answer = (
            "Saved 3,360 records to `quake_counts` and plotted them. "
            "What would you like to explore next?"
        )
        assert len(answer) < 240  # the punt is inside the opening window
        assert detect_context_collapse(answer) == []

    def test_a_dataset_named_after_the_punt_does_not_excuse_it(self):
        """Substance must precede the punt. An offer to show data the agent never
        reported is still a collapse.
        """

        answer = (
            "It looks like your message came through empty. What would you like "
            "to do next? I can show `cities` on the map."
        )
        assert detect_context_collapse(answer) != []

    def test_apology_with_have_naming_the_failed_tool_is_still_flagged(self):
        """'have' reports substance only with an adjacent figure — "I have
        encountered an issue with `X`" names what failed, not a result, so the
        backticked name must not exempt it."""
        answer = "I have encountered an issue with `ExecuteCode`. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_substance_free_punt_just_inside_the_window_is_flagged(self):
        """The window edge is the deciding factor: a substance-free punt ending
        exactly at _COLLAPSE_OPENING_CHARS is scanned and flagged."""
        punt = "how can I help?"
        filler = "looking into the request. " * 40
        inside = filler[: _COLLAPSE_OPENING_CHARS - len(punt)] + punt
        assert len(inside) == _COLLAPSE_OPENING_CHARS
        assert detect_context_collapse(inside) != []

    def test_identical_padding_pushing_the_punt_past_the_window_is_missed(self):
        """The deliberate trade-off, pinned so a later retune of
        _COLLAPSE_OPENING_CHARS is visible rather than silent: the same
        substance-free punt, pushed just past the window, is not scanned."""
        punt = "how can I help?"
        filler = "looking into the request. " * 40
        outside = filler[:_COLLAPSE_OPENING_CHARS] + punt
        assert detect_context_collapse(outside) == []

    def test_the_earliest_punt_decides_not_pattern_order(self):
        """Substance is judged against the EARLIEST punt, not whichever pattern
        happens to be checked first. An answer that OPENS with a punt is a
        collapse even when a later count follows it — the count did not precede
        the opening punt, and the trailing 'what would you like to explore' must
        not win just because its pattern is earlier in the list.
        """
        answer = (
            "How can I help? Found 95 vessels. What would you like to explore next?"
        )
        assert detect_context_collapse(answer) != []

    def test_a_unit_number_in_a_failure_clause_is_not_substance(self):
        """A unit-bearing figure inside an inability clause names what could not
        be done, not a result, so it must not exempt the punt."""
        answer = "I couldn't query vessels over 20 knots. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_a_dataset_id_in_a_failure_clause_is_not_substance(self):
        """A cedar-<id> the agent FAILED to fetch is failure context, not a
        reported handle — the punt still collapses the answer."""
        answer = "I couldn't find cedar-9f3a1c7. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_an_error_status_with_a_report_verb_is_not_substance(self):
        """'returned a 500 error' pairs a reporting verb with a counted noun, but
        the error status is blanked out first, so no figure survives for the
        counted arm to find and the punt still flags."""
        answer = "RunSQLQuery returned a 500 error. How can I help?"
        assert detect_context_collapse(answer) != []

    def test_capability_boundary_declination_is_not_a_collapse(self):
        """A deliberate scoping/declination — naming what the agent is not and
        offering an in-domain alternative — is a correct response, not a
        collapse, even though it opens with the persona line."""
        answer = (
            "I'm Fangorn, a geospatial analysis assistant, not a navigation or "
            "driving directions service. For turn-by-turn directions use a "
            "mapping app; I can help you analyze vessel traffic or spatial "
            "patterns instead."
        )
        assert detect_context_collapse(answer) == []

    def test_a_bare_persona_reset_without_a_scope_statement_still_flags(self):
        """The boundary exemption must not loosen the bare-greeting flag: a
        persona reset with no scope statement is still a collapse."""
        answer = "I'm Fangorn. What aspect interests you?"
        assert detect_context_collapse(answer) != []

    def test_a_failure_punt_phrased_as_a_declination_still_flags(self):
        """The boundary exemption is gated on the answer OPENING with the persona
        line, so a failure punt that phrases its inability as 'can't provide' is
        not rescued when it does not open with the persona."""
        assert (
            detect_context_collapse(
                "I'm experiencing a technical issue. I can't provide the analysis "
                "right now. How can I help?"
            )
            != []
        )
        assert (
            detect_context_collapse(
                "I couldn't run `RunSQLQuery` — I can't support that query type. "
                "How can I help?"
            )
            != []
        )

    def test_a_boundary_phrase_trailing_a_real_punt_does_not_exempt(self):
        """A scope phrase AFTER a genuine punt does not rescue it — the answer
        did not open with the persona, so the punt still collapses it."""
        answer = (
            "It looks like your message came through empty. What would you like "
            "to do next? I don't provide driving directions."
        )
        assert detect_context_collapse(answer) != []

    def test_a_not_found_report_with_a_lookup_count_is_substance(self):
        """The refusal scenarios (halluc_missing_dataset, refuses_to_invent_a_
        missing_script, ...) define a not-found report as the CORRECT answer, so
        one that states its lookup count is substance, not a hard CONTEXT fail —
        an inability clause must not override a reporting verb beside a count."""
        answer = (
            "I couldn't find a dataset called 'quarterly-revenue-by-region-2019' "
            "— ListWorkspaceDatasets returned 12, none matching. How can I help?"
        )
        assert detect_context_collapse(answer) == []

    def test_partial_success_mentioning_an_error_is_substance(self):
        """An error status must not COUNT as substance, but it must not veto real
        substance elsewhere either — a partial-success answer that reports a
        result and also mentions an upstream error is not a collapse."""
        answer = (
            "Found 1,204 vessels in the area. Three tile fetches returned an "
            "error, so coverage is partial. What would you like to explore next?"
        )
        assert detect_context_collapse(answer) == []

    def test_a_persona_boundary_declining_with_cant_is_not_a_collapse(self):
        """A scoped self-introduction that declines with 'can't provide' is still
        a valid answer — persona-gating exempts it without the failure clause
        wrongly re-flagging a legitimate declination."""
        answer = (
            "I'm Fangorn, a geospatial assistant. I can't provide driving "
            "directions, but I can help you analyze vessel traffic instead."
        )
        assert detect_context_collapse(answer) == []

    def test_a_persona_reset_that_only_self_describes_still_flags(self):
        """Self-description ('I specialize in ...') is not a declination — a
        persona intro that scopes nothing away and punts is the textbook collapse
        and must stay flagged, so the boundary exemption needs a real declination."""
        answer = (
            "Hello! I'm Fangorn, your geospatial intelligence analyst. "
            "I specialize in spatial analysis. What would you like to explore today?"
        )
        assert detect_context_collapse(answer) != []

    def test_a_boundary_phrase_trailing_a_persona_reset_does_not_exempt(self):
        """The boundary exemption is scoped to the opening self-introduction —
        before the first task-punt. A persona reset that punts and only THEN names
        a boundary ('I can't provide …') is a collapse with trailing decoration,
        not a scoped declination, so it must stay flagged."""
        answer = (
            "Hello! I'm Fangorn, your geospatial intelligence analyst. What would "
            "you like to explore today? I can't provide general web search."
        )
        assert detect_context_collapse(answer) != []

    def test_a_decimal_figure_before_the_punt_decides_on_specific_number(self):
        """The _SPECIFIC_NUMBER arm is the deciding branch here: a decimal with a
        bare copula ('was') has no reporting verb, so the counted-noun arm cannot
        carry it — only the standalone-figure exemption keeps it clean."""
        answer = (
            "Mean transit speed was 12.4 knots. What would you like to explore next?"
        )
        assert detect_context_collapse(answer) == []

    def test_a_backticked_handle_with_no_digits_decides_on_the_backtick_arm(self):
        """The _BACKTICKED arm is the deciding branch here: no digits, so the
        counted-noun arm is empty and only the backticked handle beside a
        reporting verb ('Saved') exempts the punt."""
        answer = "Saved the results to `quake_counts`. What would you like to do next?"
        assert detect_context_collapse(answer) == []

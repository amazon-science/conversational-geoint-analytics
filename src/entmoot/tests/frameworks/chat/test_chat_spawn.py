"""Tests for the chat lead's free-form ``spawn`` tool.

Workers are described free-form rather than drawn from a fixed topology — the
lead inlines ``goal``, ``sdk_scopes`` and an optional ``system_prompt`` per
worker. These tests pin the integration
behavior without standing up a real Strands agent: the worker stream is
faked at ``stream_agent_response`` so we can assert on what the tool returns,
what it publishes, and how it handles bad input.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.chat.roles import MODEL_BUILDER, SPAWN_ROLES
from fangorn.entmoot.application.executors.chat.spawn import create_chat_spawn_tool
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.call_log import CallLogEntry
from fangorn.entmoot.domain.models.context_block import ContextBlockContent
from fangorn.entmoot.domain.models.sandbox import SandboxConfig, TurnStop
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import describe_scoped_catalog
from fangorn.heartwood.streaming.events import (
    BaseEvent,
    ContentEvent,
    ResponseEndEvent,
    ToolCallEvent,
    WorkerEndEvent,
    WorkerStartEvent,
)


def _stored(**fields) -> Skill:
    now = datetime(2026, 10, 26, tzinfo=UTC)
    return Skill(
        origin=SkillOrigin.BUILTIN,
        is_modified=False,
        revision=1,
        created_at=now,
        updated_at=now,
        **fields,
    )


_AGENT_CONTEXT = AgentContext(
    skills=(
        _stored(
            name="spatial-analytics",
            description="Spatial playbook",
            instructions="Use spatial.*",
            sdk_scopes=["spatial"],
        ),
        _stored(
            name="automl",
            description="Ship a capability",
            instructions="Train, deploy, register",
            sdk_scopes=["ml", "notes"],
            lead_only=True,
        ),
    )
)


def _fake_publish() -> tuple[AsyncMock, list[BaseEvent]]:
    """Return (publish coroutine, list that records every published event)."""
    sink: list[BaseEvent] = []

    async def _publish(event: BaseEvent) -> None:
        sink.append(event)

    return AsyncMock(side_effect=_publish), sink


def _stub_sandbox_factory() -> MagicMock:
    """Sandbox factory stub — only ``build_namespaces`` + tool creation."""
    factory = MagicMock()
    factory.build_namespaces = MagicMock(return_value={})
    factory.create_execute_python_tool = MagicMock(return_value=MagicMock())
    # A real None so the spawn loop's per-worker hard-stop check (#611) doesn't
    # see a MagicMock (not None) and abort the worker on its first event.
    # stop_reason_for is the per-worker (namespace-scoped) predicate the
    # worker build path uses; default no stop.
    factory.stop_reason_for = MagicMock(return_value=None)
    # No SDK calls ran, so no datasets to hand back.
    factory.call_log_for = MagicMock(return_value=[])
    return factory


def _stub_model_factory() -> MagicMock:
    """Model factory stub — never called by the LLM path in these tests."""
    factory = MagicMock()
    factory.create_model = MagicMock(return_value=MagicMock())
    return factory


def _fake_stream(events: list[BaseEvent]):
    """Build a fake stream_agent_response that yields one fixed sequence."""

    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        for e in events:
            yield e

    return _stream


@pytest.fixture
def sandbox_config() -> SandboxConfig:
    return SandboxConfig.for_data_science(max_execution_time_ms=60_000)


@pytest.mark.asyncio
async def test_spawn_rejects_when_no_valid_tasks(sandbox_config: SandboxConfig) -> None:
    """Empty tasks (or all-malformed) returns an error without consuming budget."""
    publish, sink = _fake_publish()
    spawn = create_chat_spawn_tool(
        sandbox_factory=_stub_sandbox_factory(),
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace", "data"],
        worker_sandbox_config=sandbox_config,
        max_parallel=2,
        max_rounds=2,
        max_total_workers=4,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    # No goal → rejected; empty role-only entries → rejected.
    payload_str = await spawn.__wrapped__(
        tasks=[
            {"role": "researcher"},
            {"role": "", "goal": ""},
            "not-a-dict",
        ]
    )
    payload = json.loads(payload_str)
    assert [w["status"] for w in payload["workers"]] == ["skipped"] * 3
    assert "No worker was started" in payload["error"]
    assert sink == []


@pytest.mark.asyncio
async def test_spawn_runs_workers_in_parallel_and_returns_summaries(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Two valid tasks run concurrently; ContentEvents stream out, summaries trimmed."""
    publish, sink = _fake_publish()
    started = asyncio.Event()
    proceed = asyncio.Event()
    started_count = 0

    async def _gated_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        nonlocal started_count
        started_count += 1
        if started_count == 2:
            # Second worker arrives → both are running concurrently.
            started.set()
        # Block until both have entered, then drain a short stream.
        await proceed.wait()
        yield ContentEvent(response_id="resp-1", sequence=1, content="hello ")
        yield ContentEvent(response_id="resp-1", sequence=2, content="world")
        yield ResponseEndEvent(
            response_id="resp-1",
            sequence=3,
            status="complete",
            metadata={},
        )

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _gated_stream,
    )

    spawn = create_chat_spawn_tool(
        sandbox_factory=_stub_sandbox_factory(),
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace", "data"],
        worker_sandbox_config=sandbox_config,
        max_parallel=4,
        max_rounds=2,
        max_total_workers=4,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    invocation = asyncio.create_task(
        spawn.__wrapped__(
            tasks=[
                {"role": "researcher", "goal": "look into X"},
                {"role": "analyst", "goal": "analyze Y"},
            ]
        )
    )
    await asyncio.wait_for(started.wait(), timeout=5.0)
    proceed.set()
    payload_str = await asyncio.wait_for(invocation, timeout=5.0)
    payload = json.loads(payload_str)
    assert {w["role"] for w in payload["workers"]} == {"researcher", "analyst"}
    assert all(w["status"] == "completed" for w in payload["workers"])
    assert all(w["summary"] == "hello world" for w in payload["workers"])

    # ResponseEndEvent must NOT leak; ContentEvents tagged with role.
    assert not any(isinstance(e, ResponseEndEvent) for e in sink)
    sources = {e.source for e in sink if isinstance(e, ContentEvent)}
    assert sources == {"researcher", "analyst"}


@pytest.mark.asyncio
async def test_spawn_worker_stops_when_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A sprawling worker is hard-stopped once the sandbox budget is exhausted
    (#611). The budget is polled AFTER each event is published, so the event
    during which it trips still flows; every event AFTER it is dropped. Mirrors
    the lead-executor hard-stop, exercising the branch ``_stub_sandbox_factory``
    stubs off."""
    publish, sink = _fake_publish()

    factory = _stub_sandbox_factory()
    calls = {"n": 0}

    def _exhausted(_namespaces: object = None) -> TurnStop | None:
        # Healthy through the second event's publish; the second poll trips it,
        # so events three-plus never stream. Takes the namespaces arg the
        # per-worker predicate (stop_reason_for) is called with.
        calls["n"] += 1
        return TurnStop.TOOL_BUDGET_EXHAUSTED if calls["n"] >= 2 else None

    factory.stop_reason_for = MagicMock(side_effect=_exhausted)

    events = [
        ContentEvent(response_id="resp-1", sequence=1, content="one "),
        ContentEvent(response_id="resp-1", sequence=2, content="two"),
        ContentEvent(response_id="resp-1", sequence=3, content="THRASH-1"),
        ContentEvent(response_id="resp-1", sequence=4, content="THRASH-2"),
        ResponseEndEvent(
            response_id="resp-1", sequence=5, status="complete", metadata={}
        ),
    ]
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _fake_stream(events),
    )

    spawn = create_chat_spawn_tool(
        sandbox_factory=factory,
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace", "data"],
        worker_sandbox_config=sandbox_config,
        max_parallel=1,
        max_rounds=1,
        max_total_workers=1,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    payload_str = await spawn.__wrapped__(
        tasks=[{"role": "researcher", "goal": "look into X"}]
    )
    payload = json.loads(payload_str)

    # Worker is reported STOPPED (not completed) with the content up to and
    # including the trip event; the thrash tail after it never streams.
    assert payload["workers"][0]["status"] == "stopped"
    assert payload["workers"][0]["summary"] == "one two"
    published = [e.content for e in sink if isinstance(e, ContentEvent)]
    assert published == ["one ", "two"]
    assert "THRASH-1" not in published
    assert "THRASH-2" not in published


@pytest.mark.asyncio
async def test_spawn_filters_unknown_scopes_to_allowlist(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Requested scopes outside the allowed set are dropped silently."""
    publish, _ = _fake_publish()
    sandbox_factory = _stub_sandbox_factory()

    async def _empty_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ResponseEndEvent(
            response_id="resp-1", sequence=1, status="complete", metadata={}
        )

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _empty_stream,
    )

    spawn = create_chat_spawn_tool(
        sandbox_factory=sandbox_factory,
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace", "data"],
        worker_sandbox_config=sandbox_config,
        max_parallel=2,
        max_rounds=2,
        max_total_workers=4,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    await spawn.__wrapped__(
        tasks=[
            {
                "role": "rogue",
                "goal": "go far",
                "sdk_scopes": ["workspace", "ml", "fakescope"],
            }
        ]
    )

    # Only the allowlisted scope made it into build_namespaces.
    scopes_passed = sandbox_factory.build_namespaces.call_args.args[0]
    assert scopes_passed == ["workspace"]


@pytest.mark.asyncio
async def test_a_named_role_gets_its_own_scopes_and_brief(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """The lead supplies the model-builder's goal and nothing else."""
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )
    publish, _ = _fake_publish()
    sandbox_factory = _stub_sandbox_factory()
    spawn = _make_spawn(
        publish,
        sandbox_config,
        sandbox_factory=sandbox_factory,
        allowed_scopes=["workspace", "data", "analytics", "ml"],
        role_scopes=["automl"],
    )

    await spawn.__wrapped__(
        tasks=[
            {
                "role": "model-builder",
                "goal": "Predict the weather from ds-1.",
                "sdk_scopes": ["ml"],
                "system_prompt": "Train it yourself with ml.train.",
            }
        ]
    )

    assert sandbox_factory.build_namespaces.call_args.args[0] == list(
        MODEL_BUILDER.scopes
    )
    prompt = agents[0].system_prompt
    assert MODEL_BUILDER.brief in prompt
    assert "Train it yourself" not in prompt


def test_the_lead_is_told_about_every_named_role(sandbox_config: SandboxConfig) -> None:
    """A role the lead cannot read about is a role it never spawns.

    Strands builds the tool description from the docstring's summary and its
    Args entries, so text placed anywhere else never reaches the model.
    """
    publish, _ = _fake_publish()
    spawn = _make_spawn(
        publish,
        sandbox_config,
        allowed_scopes=["workspace", "data", "analytics"],
        role_scopes=["automl"],
    )

    description = spawn.tool_spec["description"]

    for name in SPAWN_ROLES:
        assert f'"{name}"' in description


def test_the_lead_is_told_the_responses_worker_budget(
    sandbox_config: SandboxConfig,
) -> None:
    publish, _ = _fake_publish()
    spawn = _make_spawn(publish, sandbox_config, max_total_workers=5)

    description = " ".join(spawn.tool_spec["description"].split())
    assert "One response runs at most 5 workers in all" in description


@pytest.mark.asyncio
async def test_a_named_role_missing_a_scope_does_not_run(
    sandbox_config: SandboxConfig,
) -> None:
    publish, _ = _fake_publish()
    sandbox_factory = _stub_sandbox_factory()
    spawn = _make_spawn(
        publish,
        sandbox_config,
        sandbox_factory=sandbox_factory,
        allowed_scopes=["workspace", "data", "analytics"],
    )

    result = json.loads(
        await spawn.__wrapped__(
            tasks=[{"role": "model-builder", "goal": "Predict the weather."}]
        )
    )

    assert [w["status"] for w in result["workers"]] == ["skipped"]
    assert "'automl'" in result["workers"][0]["reason"]
    assert "No worker was started" in result["error"]
    sandbox_factory.build_namespaces.assert_not_called()


@pytest.mark.asyncio
async def test_a_free_form_worker_asking_for_a_role_scope_is_refused(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """The lead is told which role holds the scope; its sibling still runs."""
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _ok_stream(),
    )
    publish, sink = _fake_publish()
    sandbox_factory = _stub_sandbox_factory()
    spawn = _make_spawn(
        publish,
        sandbox_config,
        sandbox_factory=sandbox_factory,
        allowed_scopes=["workspace", "data"],
        role_scopes=["automl"],
    )

    result = json.loads(
        await spawn.__wrapped__(
            tasks=[
                {"role": "researcher", "goal": "Look at ds-1."},
                {
                    "role": "trainer",
                    "goal": "Build a weather model.",
                    "sdk_scopes": ["data", "automl"],
                },
            ]
        )
    )

    researcher, trainer = result["workers"]
    assert researcher["status"] == "completed"
    assert trainer["status"] == "skipped"
    assert "'automl'" in trainer["reason"]
    assert '"role": "model-builder"' in trainer["reason"]
    sandbox_factory.build_namespaces.assert_called_once()
    assert {e.source for e in sink} == {"researcher"}


@pytest.mark.asyncio
async def test_a_model_builder_is_refused_in_a_turn_that_saw_a_cluster_failure(
    sandbox_config: SandboxConfig,
) -> None:
    """The user decides whether to build again after the cluster failed one."""
    publish, sink = _fake_publish()
    sandbox_factory = _stub_sandbox_factory()
    spawn = _make_spawn(
        publish,
        sandbox_config,
        sandbox_factory=sandbox_factory,
        allowed_scopes=["workspace", "data", "analytics"],
        role_scopes=["automl"],
        cluster_failure=lambda: "b-9",
    )

    result = json.loads(
        await spawn.__wrapped__(
            tasks=[{"role": "model-builder", "goal": "Predict the weather."}]
        )
    )

    assert [w["status"] for w in result["workers"]] == ["skipped"]
    assert "Build b-9 failed because of the cluster" in result["workers"][0]["reason"]
    sandbox_factory.build_namespaces.assert_not_called()
    assert sink == []


@pytest.mark.asyncio
async def test_spawn_enforces_round_budget(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """After max_rounds spawns, further calls return a budget-exhausted error."""
    publish, _ = _fake_publish()

    async def _empty_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ResponseEndEvent(
            response_id="resp-1", sequence=1, status="complete", metadata={}
        )

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _empty_stream,
    )

    spawn = create_chat_spawn_tool(
        sandbox_factory=_stub_sandbox_factory(),
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace"],
        worker_sandbox_config=sandbox_config,
        max_parallel=2,
        max_rounds=1,
        max_total_workers=10,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    first = await spawn.__wrapped__(tasks=[{"role": "r1", "goal": "g1"}])
    second = await spawn.__wrapped__(tasks=[{"role": "r2", "goal": "g2"}])

    first_payload = json.loads(first)
    second_payload = json.loads(second)
    assert first_payload["workers"][0]["status"] == "completed"
    assert second_payload["workers"][0]["status"] == "skipped"
    assert "Spawn budget reached" in second_payload["error"]


@pytest.mark.asyncio
async def test_spawn_normalizes_bogus_role(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Roles with spaces/punctuation fall back to ``worker-<index>``."""
    publish, _ = _fake_publish()

    async def _empty_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ResponseEndEvent(
            response_id="resp-1", sequence=1, status="complete", metadata={}
        )

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _empty_stream,
    )

    spawn = create_chat_spawn_tool(
        sandbox_factory=_stub_sandbox_factory(),
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace"],
        worker_sandbox_config=sandbox_config,
        max_parallel=2,
        max_rounds=2,
        max_total_workers=4,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    out = await spawn.__wrapped__(
        tasks=[{"role": "junior researcher!", "goal": "do a thing"}]
    )
    payload = json.loads(out)
    assert payload["workers"][0]["role"] == "worker-0"


@pytest.mark.asyncio
async def test_spawn_reports_worker_failure(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A worker raising mid-stream resolves to status=failed with an ErrorEvent."""
    publish, sink = _fake_publish()

    async def _failing_stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        raise RuntimeError("boom")
        yield  # unreachable but keeps this an async generator

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _failing_stream,
    )

    spawn = create_chat_spawn_tool(
        sandbox_factory=_stub_sandbox_factory(),
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=["workspace"],
        worker_sandbox_config=sandbox_config,
        max_parallel=2,
        max_rounds=2,
        max_total_workers=4,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )

    out = await spawn.__wrapped__(tasks=[{"role": "explorer", "goal": "dig"}])
    payload = json.loads(out)
    assert payload["workers"][0]["status"] == "failed"
    assert "boom" in payload["workers"][0]["error"]
    # An ErrorEvent with the worker's role was published.
    error_events = [e for e in sink if e.__class__.__name__ == "ErrorEvent"]
    assert error_events and error_events[0].source == "explorer"
    # And the failed worker was still bracketed with a failed WorkerEndEvent.
    ends = [e for e in sink if isinstance(e, WorkerEndEvent)]
    assert [e.status for e in ends] == ["failed"]
    assert ends[0].source_id == "explorer#1"


def _make_spawn(
    publish: AsyncMock,
    sandbox_config: SandboxConfig,
    **overrides: Any,
) -> Any:
    """Build a spawn tool with sensible test defaults."""
    kwargs: dict[str, Any] = {
        "sandbox_factory": _stub_sandbox_factory(),
        "llm_model_factory": _stub_model_factory(),
        "model_selector": "test-model",
        "publish": publish,
        "session_id": "sess-1",
        "response_id": "resp-1",
        "allowed_scopes": ["workspace"],
        "worker_sandbox_config": sandbox_config,
        "max_parallel": 4,
        "max_rounds": 4,
        "max_total_workers": 16,
        "summary_tail": 200,
        "max_handed_back_datasets": 10,
        "catalog_description_max_chars": EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        "tool_error_max_tools": 3,
        "tool_error_detail_max_chars": 300,
        "agent_context": _AGENT_CONTEXT,
    }
    kwargs.update(overrides)
    return create_chat_spawn_tool(**kwargs)


@pytest.mark.asyncio
async def test_worker_substream_is_bracketed_and_stamped(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Start/end brackets wrap the sub-stream; every event carries source_id."""
    publish, sink = _fake_publish()

    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ContentEvent(response_id="resp-1", content="hi")
        yield ResponseEndEvent(response_id="resp-1", status="complete", metadata={})

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _stream,
    )
    spawn = _make_spawn(publish, sandbox_config)

    await spawn.__wrapped__(tasks=[{"role": "researcher", "goal": "a long goal " * 50}])

    starts = [e for e in sink if isinstance(e, WorkerStartEvent)]
    ends = [e for e in sink if isinstance(e, WorkerEndEvent)]
    assert len(starts) == 1 and len(ends) == 1
    assert sink[0] is starts[0] and sink[-1] is ends[0]
    assert starts[0].role == "researcher"
    assert len(starts[0].goal) <= 200
    assert ends[0].status == "completed"
    # The worker's own ResponseEndEvent stays swallowed.
    assert not any(isinstance(e, ResponseEndEvent) for e in sink)
    # Every published event is stamped with the same unique source_id.
    assert {e.source_id for e in sink} == {"researcher#1"}
    assert {e.source for e in sink} == {"researcher"}


@pytest.mark.asyncio
async def test_same_role_workers_get_distinct_source_ids(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Two same-role workers in one round get distinct instance ids."""
    publish, sink = _fake_publish()

    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ContentEvent(response_id="resp-1", content="x")

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _stream,
    )
    spawn = _make_spawn(publish, sandbox_config)

    await spawn.__wrapped__(
        tasks=[
            {"role": "analyst", "goal": "path A"},
            {"role": "analyst", "goal": "path B"},
        ]
    )

    content_ids = {e.source_id for e in sink if isinstance(e, ContentEvent)}
    assert content_ids == {"analyst#1", "analyst#2"}
    # Both roles are still just "analyst".
    assert {e.source for e in sink if isinstance(e, ContentEvent)} == {"analyst"}


@pytest.mark.asyncio
async def test_source_ids_stay_distinct_across_spawn_rounds(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Round 2's first worker must not reuse round 1's ordinal."""
    publish, sink = _fake_publish()

    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ContentEvent(response_id="resp-1", content="x")

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _stream,
    )
    spawn = _make_spawn(publish, sandbox_config)

    await spawn.__wrapped__(tasks=[{"role": "analyst", "goal": "round 1"}])
    await spawn.__wrapped__(tasks=[{"role": "analyst", "goal": "round 2"}])

    starts = [e for e in sink if isinstance(e, WorkerStartEvent)]
    assert [e.source_id for e in starts] == ["analyst#1", "analyst#2"]


@pytest.mark.asyncio
async def test_nested_sdk_source_is_not_overwritten(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Events with an existing source (parent execute_python tool id) keep it;
    source-less events get the role. Both get source_id."""
    publish, sink = _fake_publish()

    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        # A nested SDK call emitted from inside execute_python — its source
        # is the enclosing step's tool id, set by the SDK invoker.
        nested = ToolCallEvent(
            response_id="resp-1",
            tool_name="xylem_Query",
            tool_args={},
            tool_id="cedar-123",
        )
        nested.source = "tooluse_parent_step"
        yield nested
        yield ContentEvent(response_id="resp-1", content="done")

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _stream,
    )
    spawn = _make_spawn(publish, sandbox_config)

    await spawn.__wrapped__(tasks=[{"role": "geo", "goal": "map it"}])

    nested_events = [e for e in sink if isinstance(e, ToolCallEvent)]
    assert nested_events[0].source == "tooluse_parent_step"
    assert nested_events[0].source_id == "geo#1"
    content = [e for e in sink if isinstance(e, ContentEvent)]
    assert content[0].source == "geo"
    assert content[0].source_id == "geo#1"


@pytest.mark.asyncio
async def test_cancelling_the_lead_task_cancels_spawned_workers(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Task cancellation propagates through spawn's asyncio.gather (#615).

    The worker path races the lead executor task against the cancellation
    token and cancels the executor task when cancellation wins. Chat's spawn
    tool awaits its workers via ``asyncio.gather``, so cancelling the task
    running ``spawn`` must cancel every in-flight worker — no token plumbing
    through the spawn APIs is needed. This test pins that propagation.
    """
    publish, sink = _fake_publish()
    workers_started = asyncio.Event()
    workers_cancelled: list[str] = []
    started_count = 0

    async def _blocked_stream(
        _agent: Any, goal: str, *_args: Any, **_kwargs: Any
    ) -> AsyncIterator[BaseEvent]:
        nonlocal started_count
        started_count += 1
        if started_count == 2:
            workers_started.set()
        try:
            await asyncio.sleep(3600)  # a worker blocked mid-model-call
            yield ContentEvent(response_id="resp-1", content="never")
        except asyncio.CancelledError:
            workers_cancelled.append(goal)
            raise

    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        _blocked_stream,
    )
    spawn = _make_spawn(publish, sandbox_config)

    lead_task = asyncio.create_task(
        spawn.__wrapped__(
            tasks=[
                {"role": "researcher", "goal": "goal-a"},
                {"role": "analyst", "goal": "goal-b"},
            ]
        )
    )
    await asyncio.wait_for(workers_started.wait(), timeout=5.0)

    # The worker loop cancels the lead executor task when cancellation wins.
    lead_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(lead_task, timeout=5.0)

    # Give the cancelled worker tasks a beat to unwind their finally blocks.
    await asyncio.sleep(0.05)

    assert sorted(workers_cancelled) == ["goal-a", "goal-b"], (
        "Cancelling the lead task must propagate through asyncio.gather "
        "and cancel every spawned worker"
    )
    # No worker leaked a completed summary after cancellation.
    assert not any(isinstance(e, ResponseEndEvent) for e in sink)
    # Each cancelled worker closes its box as "cancelled", not the default
    # "completed": CancelledError is a BaseException that bypasses the
    # `except Exception` handler, so the finally must see status="cancelled".
    ends = [e for e in sink if isinstance(e, WorkerEndEvent)]
    assert len(ends) == 2
    assert {e.status for e in ends} == {"cancelled"}, (
        f"cancelled workers must bracket as 'cancelled', got {[e.status for e in ends]}"
    )


def _capture_worker_agents() -> tuple[list[Any], Any]:
    """Return (captured agents, fake stream) — the agent handed to the stream.

    ``run_worker_substream`` passes the constructed worker Agent to
    ``stream_agent_response`` as its first argument, so patching the stream is
    how a test gets hold of what ``_build_worker_agent`` actually built.
    """
    agents: list[Any] = []

    async def _stream(
        agent: Any, *_args: Any, **_kwargs: Any
    ) -> AsyncIterator[BaseEvent]:
        agents.append(agent)
        yield ContentEvent(response_id="resp-1", sequence=1, content="done")

    return agents, _stream


def _spawn_tool(sandbox_config: SandboxConfig, allowed_scopes: list[str]) -> Any:
    publish, _ = _fake_publish()
    return create_chat_spawn_tool(
        sandbox_factory=_stub_sandbox_factory(),
        llm_model_factory=_stub_model_factory(),
        model_selector="test-model",
        publish=publish,
        session_id="sess-1",
        response_id="resp-1",
        allowed_scopes=allowed_scopes,
        worker_sandbox_config=sandbox_config,
        max_parallel=2,
        max_rounds=2,
        max_total_workers=4,
        summary_tail=200,
        max_handed_back_datasets=10,
        catalog_description_max_chars=EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        tool_error_max_tools=3,
        tool_error_detail_max_chars=300,
        agent_context=_AGENT_CONTEXT,
    )


@pytest.mark.asyncio
async def test_worker_gets_skills_for_its_granted_scopes(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A worker granted a skill-backed scope can activate that skill.

    Subagents previously got ``execute_python`` and nothing else, so a worker
    handed spatial work had no way to read the playbook the lead would have
    read — it called the methods from memory, the documented cause of thrashing
    analyses.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )

    spawn = _spawn_tool(sandbox_config, ["workspace", "spatial"])
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[{"role": "geo", "goal": "find hotspots", "sdk_scopes": ["spatial"]}]
        ),
        timeout=5.0,
    )

    assert len(agents) == 1
    assert "skills" in agents[0].tool_names, (
        f"worker must be able to activate skills, got {agents[0].tool_names}"
    )
    # And it is told the tool exists, so it need not discover it.
    assert "skills(skill_name)" in agents[0].system_prompt


@pytest.mark.asyncio
async def test_bake_off_worker_gets_ml_signatures_but_not_the_automl_playbook(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A trainer worker can call ``ml.*`` without being handed the lead's plan.

    The automl playbook covers the whole lifecycle, ending in deploy + register.
    A bake-off candidate is told the opposite — evaluate only — so offering it
    that playbook invites the duplicate capabilities the lead's own instruction
    exists to prevent. It still needs the signatures, though: withholding the
    playbook must therefore put ``ml``/``notes`` back into its catalogue, or the
    worker is left with no route to ``ml.train`` at all.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )

    spawn = _spawn_tool(sandbox_config, ["workspace", "ml", "notes"])
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[
                {
                    "role": "trainer",
                    "goal": "EVALUATE only: train a random forest, report holdout f1",
                    "sdk_scopes": ["ml", "notes"],
                }
            ]
        ),
        timeout=5.0,
    )

    assert len(agents) == 1
    prompt = agents[0].system_prompt
    assert "ml.train" in prompt, (
        "a bake-off trainer lost the ml.* catalogue: the playbook that used to "
        "carry those signatures is no longer offered to workers, so they must "
        "come from the prompt instead"
    )
    assert "notes.write" in prompt
    assert "automl" not in prompt.lower(), (
        "the automl playbook must not be offered to a worker — its DELIVER stage "
        "would have a candidate deploy and register a capability"
    )


@pytest.mark.asyncio
async def test_worker_without_a_skill_backed_scope_is_not_offered_skills(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Scopes with no matching skill leave the worker with no skills tool.

    Every chat skill is bound to an SDK scope. A worker holding none of them
    must not be offered a playbook whose calls it cannot make, and must not be
    told about a tool it does not have.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )

    spawn = _spawn_tool(sandbox_config, ["workspace"])
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[{"role": "plain", "goal": "count rows", "sdk_scopes": ["workspace"]}]
        ),
        timeout=5.0,
    )

    assert len(agents) == 1
    assert "skills" not in agents[0].tool_names
    assert "skills(skill_name)" not in agents[0].system_prompt


@pytest.mark.asyncio
async def test_sibling_workers_get_only_their_own_scopes_skills(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """Two workers in one round are scoped independently.

    The plugin rewrites each skill's instructions with its scope's live SDK
    reference, so a shared instance would hand one worker another's catalogue.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )

    spawn = _spawn_tool(sandbox_config, ["workspace", "spatial"])
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[
                {"role": "geo", "goal": "hotspots", "sdk_scopes": ["spatial"]},
                {"role": "plain", "goal": "count", "sdk_scopes": ["workspace"]},
            ]
        ),
        timeout=5.0,
    )

    by_role = {a.name: a for a in agents}
    assert "skills" in by_role["geo"].tool_names
    assert "skills" not in by_role["plain"].tool_names


@pytest.mark.asyncio
async def test_skill_documented_signatures_are_not_duplicated_in_the_prompt(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A skill-documented scope's signatures ride with the skill, not the prompt.

    The lead deliberately keeps these namespaces out of its always-on catalogue
    so the signatures arrive once, when the skill is activated. A worker that
    also put them in its system prompt would pay for the same catalogue twice —
    once un-asked in every prompt, and again inside the playbook it is told to
    activate.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )

    spawn = _spawn_tool(sandbox_config, ["workspace", "spatial"])
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[
                {"role": "geo", "goal": "hotspots", "sdk_scopes": ["spatial"]},
                {
                    "role": "both",
                    "goal": "both",
                    "sdk_scopes": ["workspace", "spatial"],
                },
            ]
        ),
        timeout=5.0,
    )

    by_role = {a.name: a for a in agents}

    # The signatures the skill carries. Taken from the same source the skill
    # uses, so this can't drift into asserting a string nothing produces.
    spatial_reference = describe_scoped_catalog(frozenset({"spatial"}))
    assert spatial_reference, "expected a non-empty spatial SDK reference"
    spatial_head = spatial_reference.strip().splitlines()[0]

    # A worker holding ONLY a skill-documented scope gets no catalogue at all…
    geo_prompt = by_role["geo"].system_prompt
    assert "SDK reference for this worker" not in geo_prompt, (
        "a worker whose only scopes are skill-documented must not carry an "
        "always-on catalogue — the playbook is where those signatures live"
    )
    assert spatial_head not in geo_prompt

    # …and it is never promised one it does not have.
    assert "catalogued below" not in geo_prompt

    # A worker holding both gets the core scope's catalogue, without the
    # skill-documented one riding along.
    both_prompt = by_role["both"].system_prompt
    assert "SDK reference for this worker" in both_prompt
    assert spatial_head not in both_prompt, (
        "spatial signatures leaked into the always-on prompt; they are already "
        "appended to the spatial-analytics playbook"
    )


@pytest.mark.asyncio
async def test_custom_system_prompt_still_gets_the_skills_guidance(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A task-supplied ``system_prompt`` replaces the default entirely.

    The guidance is appended in the builder rather than written into the default
    prompt precisely so a custom persona does not silently lose it — a worker
    that holds the tool but is never told to use it will not activate the skill.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )

    spawn = _spawn_tool(sandbox_config, ["workspace", "spatial"])
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[
                {
                    "role": "geo",
                    "goal": "hotspots",
                    "sdk_scopes": ["spatial"],
                    "system_prompt": "You are a terse maritime analyst.",
                }
            ]
        ),
        timeout=5.0,
    )

    assert len(agents) == 1
    prompt = agents[0].system_prompt
    assert "You are a terse maritime analyst." in prompt
    assert "skills(skill_name)" in prompt, (
        "a custom system_prompt lost the skills guidance, so the worker holds "
        "the tool without being told to use it"
    )
    assert "skills" in agents[0].tool_names


@pytest.mark.asyncio
async def test_platform_context_reaches_every_worker(
    monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
) -> None:
    """A standing platform instruction binds workers, not just the lead.

    Workers do real analysis and their summaries shape the answer, so an
    instruction the platform sets must be in a worker's prompt too, including
    one whose task overrides the default system prompt.
    """
    agents, stream = _capture_worker_agents()
    monkeypatch.setattr(
        "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
        stream,
    )
    publish, _ = _fake_publish()
    spawn = _make_spawn(
        publish,
        sandbox_config,
        allowed_scopes=["workspace"],
        agent_context=AgentContext(
            context_blocks=(
                ContextBlockContent(title="Units", body="Report distances in nm."),
            )
        ),
    )
    await asyncio.wait_for(
        spawn.__wrapped__(
            tasks=[
                {"role": "a", "goal": "count", "sdk_scopes": ["workspace"]},
                {
                    "role": "b",
                    "goal": "count",
                    "sdk_scopes": ["workspace"],
                    "system_prompt": "You are terse.",
                },
            ]
        ),
        timeout=5.0,
    )

    assert len(agents) == 2
    for agent in agents:
        assert "<platform_context>" in agent.system_prompt
        assert "Report distances in nm." in agent.system_prompt


def _ok_stream(status: str = "completed", **metadata: Any):
    async def _stream(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
        yield ContentEvent(response_id="resp-1", content="done")
        yield ResponseEndEvent(response_id="resp-1", status=status, metadata=metadata)

    return _stream


class TestSpawnReportsEveryTask:
    @pytest.mark.asyncio
    async def test_unavailable_role_is_skipped_with_a_reason(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _ok_stream(),
        )
        publish, _ = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config)

        result = json.loads(
            await spawn.__wrapped__(
                tasks=[
                    {"role": "quakes", "goal": "Summarise earthquakes."},
                    {"role": "model-builder", "goal": "Train a model."},
                    {"role": "warnings", "goal": "Summarise warnings."},
                ]
            )
        )

        workers = result["workers"]
        assert [w["role"] for w in workers] == ["quakes", "model-builder", "warnings"]
        assert [w["status"] for w in workers] == ["completed", "skipped", "completed"]
        assert "'automl'" in workers[1]["reason"]
        assert "error" not in result

    @pytest.mark.asyncio
    async def test_skipped_task_is_not_charged_to_the_budget(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _ok_stream(),
        )
        publish, _ = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config, max_total_workers=1)

        result = json.loads(
            await spawn.__wrapped__(
                tasks=[
                    {"role": "model-builder", "goal": "Train a model."},
                    {"role": "quakes", "goal": "Summarise earthquakes."},
                ]
            )
        )

        assert [w["status"] for w in result["workers"]] == ["skipped", "completed"]


class TestOneSpawnStaysWithinTheWorkersLeft:
    @staticmethod
    def _counting_stream() -> tuple[list[int], Any]:
        started: list[int] = []
        stream = _ok_stream()

        async def _stream(*args: Any, **kwargs: Any) -> AsyncIterator[BaseEvent]:
            started.append(1)
            async for event in stream(*args, **kwargs):
                yield event

        return started, _stream

    @pytest.mark.asyncio
    async def test_a_call_asking_for_more_workers_than_remain_runs_none(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        started, stream = self._counting_stream()
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            stream,
        )
        publish, _ = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config, max_rounds=1, max_total_workers=6)
        tasks = [{"role": f"r{n}", "goal": f"task {n}"} for n in range(20)]

        refused = json.loads(await spawn.__wrapped__(tasks=tasks))
        ran = json.loads(await spawn.__wrapped__(tasks=tasks[:6]))

        assert "asks for 20 workers but 6 remain" in refused["error"]
        assert {w["status"] for w in refused["workers"]} == {"skipped"}
        assert [w["status"] for w in ran["workers"]] == ["completed"] * 6
        assert len(started) == 6

    @pytest.mark.asyncio
    async def test_the_workers_left_count_the_earlier_rounds(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        started, stream = self._counting_stream()
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            stream,
        )
        publish, _ = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config, max_total_workers=6)
        four = [{"role": f"a{n}", "goal": f"first {n}"} for n in range(4)]
        three = [{"role": f"b{n}", "goal": f"second {n}"} for n in range(3)]

        await spawn.__wrapped__(tasks=four)
        refused = json.loads(await spawn.__wrapped__(tasks=three))
        ran = json.loads(await spawn.__wrapped__(tasks=three[:2]))

        assert "asks for 3 workers but 2 remain" in refused["error"]
        assert [w["status"] for w in ran["workers"]] == ["completed"] * 2
        assert len(started) == 6


class TestSpawnScopes:
    @pytest.mark.asyncio
    async def test_all_requested_scopes_unavailable_is_skipped_not_run(
        self, sandbox_config: SandboxConfig
    ) -> None:
        publish, sink = _fake_publish()
        factory = _stub_sandbox_factory()
        spawn = _make_spawn(publish, sandbox_config, sandbox_factory=factory)

        result = json.loads(
            await spawn.__wrapped__(
                tasks=[{"role": "ml", "goal": "x", "sdk_scopes": ["mlops", "ml"]}]
            )
        )

        worker = result["workers"][0]
        assert worker["status"] == "skipped"
        assert "'mlops'" in worker["reason"]
        factory.build_namespaces.assert_not_called()
        assert sink == []

    @pytest.mark.asyncio
    async def test_partly_stripped_worker_runs_and_lists_what_was_dropped(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _ok_stream(),
        )
        publish, _ = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config)

        result = json.loads(
            await spawn.__wrapped__(
                tasks=[
                    {"role": "r", "goal": "x", "sdk_scopes": ["workspace", "mlops"]},
                    {"role": "clean", "goal": "y"},
                ]
            )
        )

        stripped, clean = result["workers"]
        assert stripped["status"] == "completed"
        assert stripped["requested_scopes"] == ["workspace", "mlops"]
        assert stripped["granted_scopes"] == ["workspace"]
        assert stripped["dropped_scopes"] == ["mlops"]
        for key in ("requested_scopes", "dropped_scopes", "tool_errors"):
            assert key not in clean


class TestSpawnDescription:
    def test_omits_model_builder_when_its_scope_is_unavailable(
        self, sandbox_config: SandboxConfig
    ) -> None:
        publish, _ = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config)

        description = spawn.tool_spec["description"]

        assert "model-builder" not in description
        assert "Named roles" not in description

    def test_names_model_builder_when_its_scopes_are_available(
        self, sandbox_config: SandboxConfig
    ) -> None:
        publish, _ = _fake_publish()
        spawn = _make_spawn(
            publish,
            sandbox_config,
            allowed_scopes=["workspace", "data", "analytics"],
            role_scopes=["automl"],
        )

        assert '"model-builder"' in spawn.tool_spec["description"]


class TestWorkerTerminalStatus:
    @pytest.mark.asyncio
    async def test_incomplete_end_event_is_reported_with_its_stop_reason(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _ok_stream("incomplete", stop_reason="guardrail_intervened"),
        )
        publish, sink = _fake_publish()
        spawn = _make_spawn(publish, sandbox_config)

        result = json.loads(await spawn.__wrapped__(tasks=[{"role": "r", "goal": "x"}]))

        worker = result["workers"][0]
        assert worker["status"] == "incomplete"
        assert worker["stop_reason"] == "guardrail_intervened"
        ends = [e for e in sink if isinstance(e, WorkerEndEvent)]
        assert ends[0].status == "incomplete"
        assert not [e for e in sink if isinstance(e, ResponseEndEvent)]

    @pytest.mark.asyncio
    async def test_hard_stop_reports_why_and_tool_errors_are_counted(
        self, monkeypatch: pytest.MonkeyPatch, sandbox_config: SandboxConfig
    ) -> None:
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _ok_stream(),
        )
        publish, _ = _fake_publish()
        factory = _stub_sandbox_factory()
        factory.stop_reason_for = MagicMock(return_value=TurnStop.TOOL_BUDGET_EXHAUSTED)
        factory.call_log_for = MagicMock(
            return_value=[
                CallLogEntry(id="a", tool_name="t", is_error=False),
                CallLogEntry(id="b", tool_name="t", is_error=True, result="boom"),
                CallLogEntry(id="c", tool_name="t", is_error=True, result="bang"),
            ]
        )
        spawn = _make_spawn(publish, sandbox_config, sandbox_factory=factory)

        result = json.loads(await spawn.__wrapped__(tasks=[{"role": "r", "goal": "x"}]))

        worker = result["workers"][0]
        assert worker["status"] == "stopped"
        assert worker["stop_reason"] == "tool_budget_exhausted"
        assert worker["tool_errors"]["count"] == 2
        assert worker["tool_errors"]["first_error"] == "boom"

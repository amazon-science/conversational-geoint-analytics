"""Component test: chat sandbox variables survive across turns (#701).

Unlike the unit tests in ``tests/sandbox/test_session_namespace.py`` (which
exercise the store / snapshot / rebind pieces in isolation), this drives the
*real* ``ChatExecutor`` turn lifecycle end to end:

    executor.run(turn 1)  -> real _create_agent builds a real SandboxFactory,
                             seeds the lead executor, streams, then the finally
                             block calls snapshot_session_namespace()
    executor.run(turn 2)  -> a brand-new factory + executor for the same session
                             is SEEDED from turn 1's snapshot

Only the LLM boundary is faked: ``stream_agent_response`` is replaced with a
generator that runs code through the SAME lead executor the factory built (this
is exactly what the ``execute_python`` tool does at runtime — it calls
``executor.execute(code)`` on that instance), then yields a terminal event.
Everything else — the factory, the in-process executor, the store wiring, the
snapshot in ``finally``, the seed on the next build, and the WorkspaceObject
invoker rebind — is the production code path.

The store is shared across both ``run()`` calls, mirroring its real home on the
long-lived worker (the ChatExecutor / factory are per-turn; the store is not).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.llm import IModelRoutingSession
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
    SessionNamespaceStore,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import ResponseEndEvent


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


WORKSPACE_ID = "ws-1"
SESSION_ID = "chat-1"


class FakeValkey:
    """In-memory string KV with the ValkeyClient surface the store uses."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.kv[key] = value

    async def delete(self, key: str) -> None:
        self.kv.pop(key, None)


def _store() -> SessionNamespaceStore:
    """A durable store over an in-memory Valkey double, shared across turns."""
    return SessionNamespaceStore(FakeValkey(), ttl_s=3600)


def _executor(store: SessionNamespaceStore) -> ChatExecutor:
    """A ChatExecutor whose only faked dependency is the model factory.

    The gateway is an AsyncMock (no tool is actually invoked in these turns —
    the fake stream runs plain Python), and the model reports ``stateful =
    False`` so the real _create_agent's context-manager path is allowed.
    """
    gateway = AsyncMock()
    gateway.search_tools = AsyncMock(return_value=[])
    model = MagicMock()
    model.stateful = False
    model_factory = MagicMock()
    model_factory.create_model = MagicMock(return_value=model)
    return ChatExecutor(
        agent_context=_StaticAgentContext(),
        tool_gateway=gateway,
        workspace_id=WORKSPACE_ID,
        llm_model_factory=model_factory,
        session_namespace_store=store,
    )


def _request(execution_id: str, text: str) -> AgentExecutionRequest:
    """A chat request for a turn — same session_id, fresh execution_id."""
    from fangorn.heartwood.models import Message

    return AgentExecutionRequest(
        context=RequestContext(
            principal_id="u1",
            workspace_id=WORKSPACE_ID,
            auth_token="t",
            execution_id=execution_id,
        ),
        execution_id=execution_id,
        session_id=SESSION_ID,
        agent=AgentDefinition(
            id="chat",
            name="chat",
            description="d",
            system_prompt="sp",
            model_id="test-model",
            tool_groups=[],
        ),
        messages=[Message.user(text, message_id=f"m-{execution_id}")],
        routing_session=MagicMock(spec=IModelRoutingSession),
    )


def _buffer() -> AsyncMock:
    """A buffer whose ``execute`` runs the real coroutine (as the real one does)."""
    from fangorn.entmoot.application.buffer import EventBuffer as RealBuffer

    buffer = AsyncMock()
    buffer.execute = RealBuffer.execute.__get__(buffer, type(buffer))
    buffer.publish = AsyncMock()
    return buffer


async def _run_turn_with_effect(
    executor: ChatExecutor,
    request: AgentExecutionRequest,
    effect,
    captured: dict,
) -> None:
    """Run one full turn, applying ``effect`` mid-stream, then a terminal event.

    Spies the real ``_create_agent`` to capture the SandboxFactory it built for
    this turn (so the test can assert on the seeded/snapshotted namespace), and
    replaces the LLM stream with a generator that calls ``effect()`` — standing
    in for whatever the agent did this turn — before yielding ResponseEnd. The
    seed (on build) and snapshot (in the executor's finally) are the real code
    path; only the model's token stream is faked.
    """
    real_create_agent = executor._create_agent

    async def spy_create_agent(*args, **kwargs):
        agent, factory, budget = await real_create_agent(*args, **kwargs)
        captured["factory"] = factory
        return agent, factory, budget

    async def fake_stream(*_args, **_kwargs):
        effect()
        yield ResponseEndEvent(
            response_id=request.execution_id,
            sequence=1,
            status="complete",
            metadata={},
        )

    with (
        patch.object(executor, "_create_agent", side_effect=spy_create_agent),
        patch(
            "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
            fake_stream,
        ),
    ):
        await executor.run(request, _buffer())


async def _run_turn(
    executor: ChatExecutor,
    request: AgentExecutionRequest,
    cell_code: str,
    captured: dict,
) -> None:
    """Run one full turn, executing ``cell_code`` through the real lead executor.

    This is exactly what the ``execute_python`` tool does at runtime — it calls
    ``executor.execute(code)`` on the lead instance the factory built.
    """
    await _run_turn_with_effect(
        executor,
        request,
        lambda: captured["factory"]._lead_executor.execute(cell_code),
        captured,
    )


class TestChatVariablePersistsAcrossTurns:
    @pytest.mark.asyncio
    async def test_variable_defined_in_turn_1_is_available_in_turn_2(self):
        store = _store()
        executor = _executor(store)
        captured: dict = {}

        # --- Turn 1: agent defines a variable; snapshot fires in finally ---
        await _run_turn(
            executor, _request("resp-1", "compute it"), "carried = 41 + 1", captured
        )
        assert await store.get(
            SessionKey(workspace_id=WORKSPACE_ID, user_id="u1", session_id=SESSION_ID)
        ) == {"carried": 42}

        # --- Turn 2: fresh factory/executor for the same session is seeded ---
        await _run_turn(
            executor,
            _request("resp-2", "reuse it"),
            # This cell would NameError if the seed hadn't carried 'carried'.
            "reused = carried * 2",
            captured,
        )

        turn2_factory = captured["factory"]
        # The seeded value was present when turn 2's cell ran, and the new
        # derived value is also snapshotted for a hypothetical turn 3.
        assert turn2_factory._lead_executor.namespace["carried"] == 42
        assert turn2_factory._lead_executor.namespace["reused"] == 84
        stored = await store.get(
            SessionKey(workspace_id=WORKSPACE_ID, user_id="u1", session_id=SESSION_ID)
        )
        assert stored == {"carried": 42, "reused": 84}

    @pytest.mark.asyncio
    async def test_workspace_object_handle_is_rebound_to_the_new_turn_invoker(self):
        """A carried WorkspaceObject handle must be rebound to turn 2's invoker.

        The handle's invoker is request-scoped (bound to the turn's event loop +
        gateway); if the stale turn-1 invoker survived, chaining next turn would
        drive a dead loop. Assert the seeded handle carries turn 2's invoker.
        """
        from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import (
            WorkspaceObject,
        )

        store = _store()
        executor = _executor(store)
        captured: dict = {}

        # Turn 1: bind a real WorkspaceObject handle into the notebook, the way
        # an SDK call does at runtime — the invoker returns the handle and it
        # lands as a variable (the agent never imports the class; the sandbox's
        # guarded import would block that anyway). We inject it via the lead
        # executor's set_variables after the factory builds it.
        def turn1_stream(*_args, **_kwargs):
            handle = WorkspaceObject.from_result(
                {
                    "id": "ds-1",
                    "structure": "structured",
                    "mime_type": "application/x-parquet",
                    "table_name": "t_ds1",
                    "title": "Hot",
                    "columns": [],
                },
                invoker=captured["factory"]._lead_invoker,
            )
            captured["factory"]._lead_executor.set_variables({"hot": handle})

        await _run_turn_with_effect(
            executor, _request("resp-1", "build hot"), turn1_stream, captured
        )
        assert "hot" in await store.get(
            SessionKey(workspace_id=WORKSPACE_ID, user_id="u1", session_id=SESSION_ID)
        )

        # Turn 2: the seed happens on build; capture the handle's invoker AT THE
        # MOMENT the agent would chain on it (mid-stream), i.e. before the
        # finally re-detaches it for storage. This is the binding that matters:
        # if it were the stale turn-1 invoker (or None), a chain like
        # ``hot.summarize()`` would drive a dead loop this turn.
        observed: dict = {}

        def turn2_stream(*_args, **_kwargs):
            factory = captured["factory"]
            handle = factory._lead_executor.namespace["hot"]
            observed["handle_invoker"] = handle._invoker
            observed["lead_invoker"] = factory._lead_invoker

        await _run_turn_with_effect(
            executor, _request("resp-2", "reuse hot"), turn2_stream, captured
        )

        # The seeded handle carried turn 2's LIVE invoker while the turn ran —
        # not None, and not turn 1's stale one.
        assert observed["handle_invoker"] is observed["lead_invoker"]
        assert observed["handle_invoker"] is not None

    @pytest.mark.asyncio
    async def test_no_leak_across_sessions(self):
        """A variable in session A must not appear in session B (same worker)."""
        store = _store()
        executor = _executor(store)
        captured: dict = {}

        await _run_turn(executor, _request("resp-A", "in A"), "only_in_a = 1", captured)

        # A different session on the same executor/store.
        from fangorn.heartwood.models import Message

        req_b = AgentExecutionRequest(
            context=RequestContext(
                principal_id="u1",
                workspace_id=WORKSPACE_ID,
                auth_token="t",
                execution_id="resp-B",
            ),
            execution_id="resp-B",
            session_id="chat-2",  # different session
            agent=AgentDefinition(
                id="chat",
                name="chat",
                description="d",
                system_prompt="sp",
                model_id="test-model",
                tool_groups=[],
            ),
            messages=[Message.user("in B", message_id="m-B")],
            routing_session=MagicMock(spec=IModelRoutingSession),
        )
        # This cell asserts 'only_in_a' is NOT defined in session B's namespace.
        assert_isolated = (
            "assert 'only_in_a' not in dir(), 'session A var leaked into B'\nb_var = 2"
        )
        await _run_turn(executor, req_b, assert_isolated, captured)
        # Session B's cell ran without the assertion firing (would surface as a
        # failed cell, but namespace still snapshots b_var).
        assert await store.get(
            SessionKey(workspace_id=WORKSPACE_ID, user_id="u1", session_id="chat-2")
        ) == {"b_var": 2}
        assert await store.get(
            SessionKey(workspace_id=WORKSPACE_ID, user_id="u1", session_id=SESSION_ID)
        ) == {"only_in_a": 1}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

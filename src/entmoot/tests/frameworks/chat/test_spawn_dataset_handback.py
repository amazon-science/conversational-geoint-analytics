"""A spawned worker hands the datasets it made back to the lead as references.

The end-to-end test drives a REAL ``SandboxFactory`` and ``SDKToolInvoker``:
workers run with ``emit_events=False``, so the hand-back must come from the
worker invoker's call log, and that source is what is asserted.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.chat.spawn import create_chat_spawn_tool
from fangorn.entmoot.application.executors.worker_substream import trim_summary
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.call_log import CallLogEntry
from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.heartwood.models import ToolInvocationResult
from fangorn.heartwood.streaming.events import BaseEvent, ContentEvent, ToolReturnEvent

_SAVE_TOOL = "xylem-workspace_SaveDataset"


def _receipt(dataset_id: str, title: str) -> dict[str, Any]:
    """A workspace-object receipt, shaped as the gateway returns one."""
    return {
        "id": dataset_id,
        "title": title,
        "table_name": f"t_{dataset_id.replace('-', '_')}",
        "structure": "structured",
        "mime_type": "application/vnd.apache.parquet",
        "location": f"s3://bucket/{dataset_id}.parquet",
        "size": 12,
        "dimensions": {
            "tabular": {
                "columns": [
                    {"name": "airport", "type": "VARCHAR"},
                    {"name": "dist_m", "type": "DOUBLE"},
                ]
            }
        },
    }


def _made(dataset_id: str, title: str = "made") -> CallLogEntry:
    """A call that persisted a dataset: the gateway set ``datastore_ref``."""
    return CallLogEntry(
        id="cedar-made",
        tool_name=_SAVE_TOOL,
        result=_receipt(dataset_id, title),
        datastore_ref=dataset_id,
    )


def _spawn(sandbox_factory: Any, publish: Any, **overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "sandbox_factory": sandbox_factory,
        "llm_model_factory": MagicMock(),
        "model_selector": "test-model",
        "publish": publish,
        "session_id": "sess-1",
        "response_id": "resp-1",
        "allowed_scopes": ["workspace"],
        "worker_sandbox_config": SandboxConfig.for_data_science(
            max_execution_time_ms=60_000
        ),
        "max_parallel": 4,
        "max_rounds": 4,
        "max_total_workers": 16,
        "summary_tail": 4000,
        "max_handed_back_datasets": 10,
        "catalog_description_max_chars": EntmootConfig.model_fields[
            "sandbox_catalog_description_max_chars"
        ].default,
        "tool_error_max_tools": 3,
        "tool_error_detail_max_chars": 300,
        "agent_context": AgentContext(),
    }
    kwargs.update(overrides)
    return create_chat_spawn_tool(**kwargs)


def _stub_factory(call_log: Any) -> MagicMock:
    factory = MagicMock()
    factory.build_namespaces = MagicMock(
        side_effect=lambda scopes, notes_author: {"role": notes_author}
    )
    factory.create_execute_python_tool = MagicMock(return_value=MagicMock())
    factory.stop_reason_for = MagicMock(return_value=None)
    factory.call_log_for = MagicMock(side_effect=call_log)
    return factory


def _ids(described: list[str]) -> list[str]:
    """The ids off ``[<id>] <title>`` dataset summaries."""
    return [d[1 : d.index("]")] for d in described]


class TestTrimSummary:
    def test_text_within_the_limit_is_unchanged(self) -> None:
        assert trim_summary("short answer", 100) == "short answer"

    def test_a_cut_starts_on_a_whole_line_behind_a_marker(self) -> None:
        text = "intro line\n| ME | FAA_AIRPORT_CODE |\n| ok | row |\nFinal answer."

        trimmed = trim_summary(text, 40)

        assert trimmed == "[earlier output trimmed]\n| ok | row |\nFinal answer."

    def test_a_cut_exactly_on_a_line_boundary_keeps_that_line(self) -> None:
        text = "dropped\nkept line"

        assert trim_summary(text, 9) == "[earlier output trimmed]\nkept line"

    def test_a_tail_with_no_line_break_is_kept_as_sliced(self) -> None:
        assert trim_summary("x" * 50, 10) == "[earlier output trimmed]\n" + "x" * 10


class TestSpawnHandsBackDatasets:
    @pytest.mark.asyncio
    async def test_datasets_come_from_the_worker_invokers_call_log(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Real factory + invoker: the worker's SDK call reaches the lead's result.

        The worker's call runs on a thread, as execute_python does, through the
        invoker the factory built for that worker. No ToolReturnEvent is
        published (workers emit none), and the turn's call log still holds the
        entry afterwards — the hand-back reads it, it does not take it.
        """
        published: list[BaseEvent] = []

        async def _publish(event: BaseEvent) -> None:
            published.append(event)

        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=ToolInvocationResult(
                artifact=_receipt("ds-real", "Airports within 50 km"),
                datastore_ref="ds-real",
            )
        )
        factory = SandboxFactory(
            gateway=gateway,
            loop=asyncio.get_running_loop(),
            request_context=MagicMock(workspace_id="ws-1"),
            wrap_objects=True,
            publish=_publish,
            response_id="resp-1",
        )
        built: list[dict[str, Any]] = []

        def _fake_build(task, pool, namespaces, **_kwargs):  # noqa: ANN001, ANN202
            built.append(namespaces)
            return MagicMock(), (lambda: None)

        async def _worker_runs_a_cell(
            *_args: Any, **_kwargs: Any
        ) -> AsyncIterator[BaseEvent]:
            invoker = factory._invoker_by_namespaces[id(built[-1])]
            await asyncio.to_thread(
                invoker.invoke, _SAVE_TOOL, {"name": "Airports within 50 km"}
            )
            yield ContentEvent(response_id="resp-1", content="Saved the airports.")

        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.chat.spawn._build_worker_agent",
            _fake_build,
        )
        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _worker_runs_a_cell,
        )

        out = await _spawn(factory, _publish).__wrapped__(
            tasks=[{"role": "fetch-airports", "goal": "find airports near quakes"}]
        )

        worker = json.loads(out)["workers"][0]
        assert worker["status"] == "completed"
        [described] = worker["datasets"]
        assert described.startswith("[ds-real] Airports within 50 km")
        assert "table: t_ds_real" in described
        assert "airport:VARCHAR" in described
        assert "s3://" not in described
        assert not any(isinstance(e, ToolReturnEvent) for e in published)
        assert [e.tool_name for e in factory.drain_call_logs()] == [_SAVE_TOOL]

    @pytest.mark.asyncio
    async def test_a_failed_worker_still_hands_back_what_it_made(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        factory = _stub_factory(lambda ns: [_made("ds-partial", "half done")])

        async def _crashes(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
            raise RuntimeError("boom")
            yield  # unreachable; keeps this an async generator

        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _crashes,
        )

        out = await _spawn(factory, AsyncMock()).__wrapped__(
            tasks=[{"role": "explorer", "goal": "dig"}]
        )

        worker = json.loads(out)["workers"][0]
        assert worker["status"] == "failed"
        assert _ids(worker["datasets"]) == ["ds-partial"]
        factory.call_log_for.assert_called_once_with({"role": "explorer"})

    @pytest.mark.asyncio
    async def test_each_worker_gets_only_its_own_datasets(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        factory = _stub_factory(lambda ns: [_made(f"ds-{ns['role']}", ns["role"])])

        async def _quiet(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
            yield ContentEvent(response_id="resp-1", content="done")

        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _quiet,
        )

        out = await _spawn(factory, AsyncMock()).__wrapped__(
            tasks=[{"role": "a", "goal": "one"}, {"role": "b", "goal": "two"}]
        )

        handed_back = {
            w["role"]: _ids(w["datasets"]) for w in json.loads(out)["workers"]
        }
        assert handed_back == {"a": ["ds-a"], "b": ["ds-b"]}

    @pytest.mark.asyncio
    async def test_the_omitted_count_reaches_the_lead(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        factory = _stub_factory(lambda ns: [_made(f"ds-{i}") for i in range(4)])

        async def _quiet(*_args: Any, **_kwargs: Any) -> AsyncIterator[BaseEvent]:
            yield ContentEvent(response_id="resp-1", content="done")

        monkeypatch.setattr(
            "fangorn.entmoot.application.executors.worker_substream.stream_agent_response",
            _quiet,
        )

        out = await _spawn(
            factory, AsyncMock(), max_handed_back_datasets=3
        ).__wrapped__(tasks=[{"role": "a", "goal": "one"}])

        worker = json.loads(out)["workers"][0]
        assert _ids(worker["datasets"]) == ["ds-1", "ds-2", "ds-3"]
        assert worker["datasets_omitted"] == 1

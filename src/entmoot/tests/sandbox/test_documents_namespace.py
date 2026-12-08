"""Tests for the SDK ``documents`` namespace: validated, persisted citations.

Xylem is the authority on page and bbox; the namespace must publish a
``CitationEvent`` only for citations Xylem returned, and never let a fully
rejected request read as success.
"""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.documents import (
    CitationRejected,
    DocumentsNamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.heartwood.models import ToolContent, ToolInvocationResult
from fangorn.heartwood.streaming.events import (
    CitationEvent,
    ToolCallEvent,
    ToolReturnEvent,
)


class _Handle:
    def __init__(self, dataset_id: str) -> None:
        self.id = dataset_id


def _citation(block_id: str, *, page: int = 4) -> dict:
    return {
        "dataset_id": "chunks-1",
        "block_id": block_id,
        "document_id": "doc-1",
        "document_title": "Q3 Inspection Report.pdf",
        "block_type": "LAYOUT_TEXT",
        "page": page,
        "bbox": {"left": 0.1, "top": 0.2, "width": 0.5, "height": 0.1},
        "text": f"text of {block_id}",
    }


def _resolution(citations: list[dict], rejected: list[dict] | None = None) -> dict:
    return {"citations": citations, "rejected": rejected or []}


class _RunningLoop:
    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        return self._loop

    def __exit__(self, *exc) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


def _stub(resolution: dict) -> tuple[DocumentsNamespace, MagicMock]:
    invoker = MagicMock(spec=SDKToolInvoker)
    invoker.invoke.return_value = resolution
    invoker.emit_citation.side_effect = range(1, 100)
    return DocumentsNamespace(invoker), invoker


class TestCite:
    def test_sends_the_handle_id_and_block_ids_not_coordinates(self):
        namespace, invoker = _stub(_resolution([_citation("b1")]))

        namespace.cite(_Handle("chunks-1"), ["b1"])

        tool, arguments = invoker.invoke.call_args.args
        assert tool == "xylem-workspace_ResolveCitations"
        assert arguments == {"dataset_id": "chunks-1", "block_ids": ["b1"]}

    def test_a_single_block_id_string_is_accepted(self):
        namespace, invoker = _stub(_resolution([_citation("b1")]))

        namespace.cite(_Handle("chunks-1"), "b1")

        assert invoker.invoke.call_args.args[1]["block_ids"] == ["b1"]

    def test_emits_exactly_the_citations_xylem_returned(self):
        namespace, invoker = _stub(
            _resolution(
                [_citation("b1"), _citation("b2", page=5)],
                [{"block_id": "made-up", "reason": "no block with this id"}],
            )
        )

        result = namespace.cite(_Handle("chunks-1"), ["b1", "b2", "made-up"])

        emitted = [c.args[0].block_id for c in invoker.emit_citation.call_args_list]
        assert emitted == ["b1", "b2"]
        assert [c["reference_number"] for c in result["cited"]] == [1, 2]
        assert result["cited"][1]["page"] == 5
        assert result["rejected"] == [
            {"block_id": "made-up", "reason": "no block with this id"}
        ]

    def test_rejecting_everything_raises_and_emits_nothing(self):
        namespace, invoker = _stub(
            _resolution([], [{"block_id": "made-up", "reason": "no block"}])
        )

        with pytest.raises(CitationRejected, match="made-up: no block"):
            namespace.cite(_Handle("chunks-1"), ["made-up"])

        invoker.emit_citation.assert_not_called()

    def test_a_malformed_reply_is_neither_cited_nor_treated_as_empty(self):
        namespace, invoker = _stub({"text": "Error: something"})

        with pytest.raises(RuntimeError, match="unexpected payload"):
            namespace.cite(_Handle("chunks-1"), ["b1"])

        invoker.emit_citation.assert_not_called()

    @pytest.mark.parametrize("block_ids", [[], [""], [1], None])
    def test_unusable_block_ids_never_reach_xylem(self, block_ids):
        namespace, invoker = _stub(_resolution([]))

        with pytest.raises((ValueError, TypeError)):
            namespace.cite(_Handle("chunks-1"), block_ids)

        invoker.invoke.assert_not_called()

    def test_dataset_without_an_id_is_refused(self):
        namespace, invoker = _stub(_resolution([]))

        with pytest.raises(ValueError, match="chunk dataset"):
            namespace.cite(object(), ["b1"])

        invoker.invoke.assert_not_called()


class TestUndeliveredCitations:
    """A citation Xylem validated but the stream never carried must not be
    reported as cited: there is no persisted part for its marker to open."""

    def test_an_undelivered_citation_is_listed_under_rejected(self):
        namespace, invoker = _stub(_resolution([_citation("b1"), _citation("b2")]))
        invoker.emit_citation.side_effect = [None, 1]

        result = namespace.cite(_Handle("chunks-1"), ["b1", "b2"])

        assert [c["block_id"] for c in result["cited"]] == ["b2"]
        assert result["cited"][0]["reference_number"] == 1
        [rejected] = result["rejected"]
        assert rejected["block_id"] == "b1"
        assert "could not be delivered" in rejected["reason"]

    def test_delivery_failure_keeps_xylems_own_rejections(self):
        namespace, invoker = _stub(
            _resolution(
                [_citation("b1"), _citation("b2")],
                [{"block_id": "made-up", "reason": "no block"}],
            )
        )
        invoker.emit_citation.side_effect = [None, 1]

        result = namespace.cite(_Handle("chunks-1"), ["b1", "b2", "made-up"])

        assert [r["block_id"] for r in result["rejected"]] == ["made-up", "b1"]

    def test_nothing_delivered_raises_rather_than_reporting_success(self):
        namespace, invoker = _stub(_resolution([_citation("b1")]))
        invoker.emit_citation.side_effect = [None]

        with pytest.raises(CitationRejected, match="could not be delivered"):
            namespace.cite(_Handle("chunks-1"), ["b1"])


class TestEmittedEvents:
    """Through a real invoker, so the CitationEvent that reaches the stream (and
    from there the persisted CitationPart) is what the UI will draw."""

    def _run(self, cites: list[list[str]]) -> list:
        by_id = {b: _citation(b) for b in ("b1", "b2")}
        gateway = MagicMock()

        async def invoke_tool(qualified_name, arguments, tool_call_id=None):
            found = [by_id[b] for b in arguments["block_ids"] if b in by_id]
            return ToolInvocationResult(
                content=[ToolContent.from_text(json.dumps(_resolution(found)))]
            )

        gateway.invoke_tool = AsyncMock(side_effect=invoke_tool)
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-1"
            )
            documents = DocumentsNamespace(invoker)
            for block_ids in cites:
                documents.cite(_Handle("chunks-1"), block_ids)
        return published

    def test_citation_event_carries_xylems_geometry(self):
        published = self._run([["b1"]])

        assert [type(e) for e in published] == [
            ToolCallEvent,
            ToolReturnEvent,
            CitationEvent,
        ]
        event = published[-1]
        assert event.response_id == "resp-1"
        assert event.document_id == "doc-1"
        assert event.document_title == "Q3 Inspection Report.pdf"
        assert event.dataset_id == "chunks-1"
        assert event.block_id == "b1"
        assert event.page == 4
        assert event.text == "text of b1"
        assert event.citation_id == "chunks-1:b1"
        assert event.reference_number == 1
        assert event.bbox.model_dump() == {
            "left": 0.1,
            "top": 0.2,
            "width": 0.5,
            "height": 0.1,
        }
        assert event.message_part is True

    def test_reference_numbers_follow_first_citation_order(self):
        published = self._run([["b2", "b1"]])

        events = [e for e in published if isinstance(e, CitationEvent)]
        assert [(e.block_id, e.reference_number) for e in events] == [
            ("b2", 1),
            ("b1", 2),
        ]

    def test_citing_a_block_again_reuses_its_number_and_publishes_nothing(self):
        published = self._run([["b1"], ["b2", "b1"]])

        events = [e for e in published if isinstance(e, CitationEvent)]
        assert [(e.block_id, e.reference_number) for e in events] == [
            ("b1", 1),
            ("b2", 2),
        ]


class TestPublishFailure:
    """``emit_citation`` records a block only once its event was published."""

    @staticmethod
    def _citation_model():
        from fangorn.heartwood.models import ResolvedCitation

        return ResolvedCitation.model_validate(_citation("b1"))

    def _invoker(self, loop, publish):
        return SDKToolInvoker(
            gateway=MagicMock(), loop=loop, publish=publish, response_id="resp-1"
        )

    def test_a_failed_publish_takes_no_number_and_a_retry_publishes(self):
        published: list = []
        healthy = False

        async def publish(event):
            if not healthy:
                raise RuntimeError("stream gone")
            published.append(event)

        with _RunningLoop() as loop:
            invoker = self._invoker(loop, publish)
            citation = self._citation_model()

            assert invoker.emit_citation(citation) is None
            assert published == []

            healthy = True
            assert invoker.emit_citation(citation) == 1

        assert [e.block_id for e in published] == ["b1"]
        assert published[0].reference_number == 1

    def test_a_failed_publish_does_not_burn_a_reference_number(self):
        from fangorn.heartwood.models import ResolvedCitation

        published: list = []
        fail_first = True

        async def publish(event):
            nonlocal fail_first
            if fail_first:
                fail_first = False
                raise RuntimeError("stream gone")
            published.append(event)

        with _RunningLoop() as loop:
            invoker = self._invoker(loop, publish)
            assert invoker.emit_citation(self._citation_model()) is None
            second = ResolvedCitation.model_validate(_citation("b2"))

            assert invoker.emit_citation(second) == 1

    def test_no_publish_sink_means_not_delivered(self):
        invoker = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), publish=None)

        assert invoker.emit_citation(self._citation_model()) is None

    def test_other_events_still_swallow_publish_failures(self):
        async def publish(event):
            raise RuntimeError("stream gone")

        with _RunningLoop() as loop:
            invoker = self._invoker(loop, publish)

            invoker.publish_status("working")  # must not raise


class TestAnalyze:
    """An uploaded document is extracted through the namespace that cites it."""

    def test_extracts_the_handle_into_a_titled_chunk_dataset(self):
        namespace, invoker = _stub({"id": "chunks-1"})
        invoker.coerce_ref.side_effect = lambda ref: {"id": ref["id"]}
        document = {"id": "upload-1", "title": "IR-2026-0417.pdf"}

        chunks = namespace.analyze(document)

        tool, arguments = invoker.invoke.call_args.args
        assert tool == "roots-text-documents_AnalyzeDocument"
        assert arguments == {
            "document": {"id": "upload-1"},
            "output_title": "IR-2026-0417.pdf blocks",
        }
        invoker.coerce_ref.assert_called_once_with(document)
        assert chunks == {"id": "chunks-1"}

    def test_a_bare_id_and_an_explicit_title_are_accepted(self):
        namespace, invoker = _stub({"id": "chunks-1"})
        invoker.coerce_ref.side_effect = lambda ref: ref

        namespace.analyze("upload-1", title="report chunks")

        _tool, arguments = invoker.invoke.call_args.args
        assert arguments == {"document": "upload-1", "output_title": "report chunks"}

"""Artifact lineage recording from the SDK invoker.

``artifacts.write`` / ``artifacts.update`` hand the persisted handle to
``SDKToolInvoker.record_artifact_lineage``, which extracts the artifact id and
posts ONLY that to the gateway. Xylem derives the parents from the datasets this
execution consumed, so the invoker never computes or supplies a parent list. The
call is best-effort: a failure must never propagate back as a tool error,
because the artifact is already saved.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker


class _RunningLoop:
    """A real event loop running in a background thread for the invoker."""

    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        return self._loop

    def __exit__(self, *exc) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


class TestRecordArtifactLineage:
    def test_posts_id_and_session_execution_ids(self):
        """The invoker sends the id + the session's execution ids — parents are
        Xylem's to derive from those executions' recorded consumed edges."""
        gateway = MagicMock()
        gateway.record_artifact_lineage = AsyncMock()

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway,
                loop=loop,
                session_execution_ids=["exec-0", "exec-1"],
            )
            inv.record_artifact_lineage({"id": "doc-1", "title": "Report"})

        gateway.record_artifact_lineage.assert_awaited_once_with(
            "doc-1", ["exec-0", "exec-1"]
        )

    def test_no_session_ids_posts_empty_list(self):
        """Without a session set (one-shot/test), the id posts with an empty
        list — Xylem falls back to this request's own execution (per-turn)."""
        gateway = MagicMock()
        gateway.record_artifact_lineage = AsyncMock()

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            inv.record_artifact_lineage({"id": "doc-1"})

        gateway.record_artifact_lineage.assert_awaited_once_with("doc-1", [])

    def test_no_id_is_a_noop(self):
        """A result with no usable id skips lineage entirely (no gateway call)."""
        gateway = MagicMock()
        gateway.record_artifact_lineage = AsyncMock()

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            inv.record_artifact_lineage({"title": "no id here"})

        gateway.record_artifact_lineage.assert_not_awaited()

    def test_gateway_failure_is_swallowed(self):
        """A lineage failure must not raise — the artifact is already saved."""
        gateway = MagicMock()
        gateway.record_artifact_lineage = AsyncMock(side_effect=RuntimeError("boom"))

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            # Must not raise.
            inv.record_artifact_lineage({"id": "doc-1"})

        gateway.record_artifact_lineage.assert_awaited_once_with("doc-1", [])

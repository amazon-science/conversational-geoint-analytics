"""``ui.snapshot()``: ask the browser for the map and hand the model the image.

Drives a real SDKToolInvoker on a real loop thread, as in a chat turn: the
namespace emits a ``capture_map_snapshot`` UI action, a fake browser answers
through the mailbox, and the image comes back on the execute_python result.
"""

from __future__ import annotations

import asyncio
import base64
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.map_snapshot import MapSnapshotSubmission
from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import (
    MapSnapshotUnavailable,
    UINamespace,
)
from fangorn.entmoot.infrastructure.sandbox.tool import create_execute_python_tool
from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import UIActionEvent

JPEG = b"\xff\xd8\xff\xe0" + b"\x01" * 48

_SERVED = frozenset({ClientCapability.MAP_SNAPSHOT})


class _RunningLoop:
    """A real event loop running in a background thread for the invoker."""

    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        return self._loop

    def __exit__(self, *exc: object) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


class _FakeBrowser:
    """Answers each capture request it sees on the stream, like the UI does."""

    def __init__(self, reply: MapSnapshotSubmission | None) -> None:
        self.reply = reply
        self.events: list[UIActionEvent] = []
        self.waits: list[tuple[str, str, float]] = []
        self._replies: dict[tuple[str, str], MapSnapshotSubmission] = {}

    async def publish(self, event: object) -> None:
        if isinstance(event, UIActionEvent):
            self.events.append(event)
            if event.action == "capture_map_snapshot" and self.reply is not None:
                key = (event.execution_id, event.params["request_id"])
                self._replies[key] = self.reply

    wait_s = 10.0

    async def deliver(
        self, execution_id: str, request_id: str, submission: MapSnapshotSubmission
    ) -> bool:
        self._replies[(execution_id, request_id)] = submission
        return True

    async def wait_for(
        self, execution_id: str, request_id: str, timeout_s: float
    ) -> MapSnapshotSubmission | None:
        self.waits.append((execution_id, request_id, timeout_s))
        return self._replies.pop((execution_id, request_id), None)


class _ToolContext:
    def __init__(self, tool_use_id: str) -> None:
        self.tool_use = {"toolUseId": tool_use_id}


def _image_reply() -> MapSnapshotSubmission:
    return MapSnapshotSubmission(
        image_base64=base64.b64encode(JPEG).decode(), width=800, height=500
    )


def _invoker(
    loop: asyncio.AbstractEventLoop,
    browser: _FakeBrowser,
    *,
    with_mailbox: bool = True,
) -> SDKToolInvoker:
    return SDKToolInvoker(
        gateway=MagicMock(),
        loop=loop,
        publish=browser.publish,
        response_id="exec-1",
        map_snapshots=browser if with_mailbox else None,
        client_capabilities=_SERVED if with_mailbox else frozenset(),
    )


class TestSnapshot:
    def test_emits_a_capture_request_and_attaches_the_reply(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            invoker.set_parent_tool_id("tooluse_1")

            info = UINamespace(invoker).snapshot(max_size=640)

            images = invoker.take_attached_images("tooluse_1")

        [event] = browser.events
        assert event.action == "capture_map_snapshot"
        # A read request: nothing went through Xylem's UIAction validation.
        assert event.validated is False
        assert event.execution_id == "exec-1"
        assert event.params["max_size"] == 640
        assert len(event.params["request_id"]) == 32
        assert info["attached"] is True
        assert (info["width"], info["height"], info["bytes"]) == (800, 500, len(JPEG))
        assert images == [{"image": {"format": "jpeg", "source": {"bytes": JPEG}}}]

    def test_size_is_clamped_and_the_wait_is_server_side(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            UINamespace(invoker).snapshot(max_size=10_000)

        assert browser.events[0].params["max_size"] == 1280
        assert browser.waits[0][2] == browser.wait_s

    def test_no_browser_channel_fails_fast_without_emitting(self):
        """Saved and scheduled scripts get no mailbox: no wait, a clear error."""
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser, with_mailbox=False)

            with pytest.raises(MapSnapshotUnavailable, match="needs a browser"):
                UINamespace(invoker).snapshot()

        assert browser.events == []
        assert browser.waits == []

    def test_unanswered_request_times_out_with_a_clear_error(self):
        browser = _FakeBrowser(reply=None)
        browser.wait_s = 1.0
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)

            with pytest.raises(MapSnapshotUnavailable, match="No browser answered"):
                UINamespace(invoker).snapshot()

            assert invoker.take_attached_images(None) == []
        # The configured wait reaches the mailbox, not a hard-coded constant.
        assert browser.waits[0][2] == 1.0

    def test_browser_error_is_reported(self):
        browser = _FakeBrowser(MapSnapshotSubmission(error="No map is open."))
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)

            with pytest.raises(MapSnapshotUnavailable, match="No map is open"):
                UINamespace(invoker).snapshot()

    def test_publish_failure_is_reported_without_waiting(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(
                gateway=MagicMock(),
                loop=loop,
                publish=AsyncMock(side_effect=ConnectionError("valkey down")),
                response_id="exec-1",
                map_snapshots=browser,
                client_capabilities=_SERVED,
            )

            with pytest.raises(MapSnapshotUnavailable, match="Could not send"):
                UINamespace(invoker).snapshot()

        assert browser.waits == []


class TestExecutePythonCarriesTheImage:
    def test_snapshot_image_rides_the_tool_result(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            tool = create_execute_python_tool(
                SandboxConfig.for_data_science(max_execution_time_ms=10_000),
                {"ui": UINamespace(invoker)},
                invoker=invoker,
            )

            result = tool._tool_func(
                code="info = ui.snapshot()\nprint(info['width'])",
                description="look at the map",
                tool_context=_ToolContext("tooluse_snap"),
            )

        assert isinstance(result, dict)
        assert result["status"] == "success"
        text, image = result["content"]
        assert text["text"].strip() == "800"
        assert image == {"image": {"format": "jpeg", "source": {"bytes": JPEG}}}
        # Drained: the next cell's result does not carry it again.
        assert invoker.take_attached_images("tooluse_snap") == []

    def test_cell_without_a_snapshot_still_returns_text(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            tool = create_execute_python_tool(
                SandboxConfig.for_data_science(max_execution_time_ms=10_000),
                {"ui": UINamespace(invoker)},
                invoker=invoker,
            )

            result = tool._tool_func(
                code="print('hi')",
                description="plain",
                tool_context=_ToolContext("tooluse_plain"),
            )

        assert result.strip() == "hi"

    def test_images_attach_to_the_step_that_took_them(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            invoker.set_parent_tool_id("tooluse_a")
            invoker.attach_image("jpeg", b"a")
            invoker.set_parent_tool_id("tooluse_b")
            invoker.attach_image("png", b"b")

            assert invoker.take_attached_images("tooluse_b") == [
                {"image": {"format": "png", "source": {"bytes": b"b"}}}
            ]
            assert len(invoker.take_attached_images("tooluse_a")) == 1


class TestFactoryWiring:
    def _factory(self, loop: asyncio.AbstractEventLoop, browser: _FakeBrowser):
        return SandboxFactory(
            gateway=MagicMock(),
            loop=loop,
            request_context=RequestContext(
                workspace_id="ws-1", principal_id="user-1", auth_token="t"
            ),
            publish=browser.publish,
            response_id="exec-1",
            map_snapshots=browser,
            client_capabilities=_SERVED,
        )

    def test_only_the_emitting_lead_invoker_can_snapshot(self):
        """A spawned worker's ui.* never reaches the browser, so it gets no mailbox."""
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            factory = self._factory(loop, browser)
            lead = factory.build_namespaces(["ui"], emit_events=True)
            worker = factory.build_namespaces(["ui"], emit_events=False)

            assert lead["ui"]._invoker.can_request_map_snapshot
            assert not worker["ui"]._invoker.can_request_map_snapshot


class TestImageOwnershipUnderConcurrentCells:
    """Strands dispatches cells concurrently; their set/clear of the shared
    parent id interleave. An image must still land on the cell that took it."""

    def test_image_belongs_to_the_cell_bound_on_its_thread(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            # Cell B's dispatch overwrote the shared id while A runs.
            invoker.set_parent_tool_id("tooluse_b")
            done = threading.Event()

            def cell_a() -> None:
                invoker.bind_cell("tooluse_a")
                invoker.attach_image("jpeg", b"a")
                done.set()

            thread = threading.Thread(target=cell_a)
            thread.start()
            thread.join(timeout=5)

            assert done.is_set()
            assert invoker.take_attached_images("tooluse_b") == []
            assert invoker.take_attached_images("tooluse_a") == [
                {"image": {"format": "jpeg", "source": {"bytes": b"a"}}}
            ]

    def test_overlapping_execute_python_calls_each_get_their_own_image(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            tool = create_execute_python_tool(
                SandboxConfig.for_data_science(max_execution_time_ms=10_000),
                {"ui": UINamespace(invoker)},
                invoker=invoker,
            )
            results: dict[str, object] = {}

            def call(step: str, code: str) -> None:
                results[step] = tool._tool_func(
                    code=code, description=step, tool_context=_ToolContext(step)
                )

            snap = threading.Thread(
                target=call,
                args=("tooluse_snap", "import time\ntime.sleep(0.3)\nui.snapshot()"),
            )
            plain = threading.Thread(target=call, args=("tooluse_plain", "print(1)"))
            snap.start()
            plain.start()
            snap.join(timeout=10)
            plain.join(timeout=10)

        assert isinstance(results["tooluse_snap"], dict)
        assert results["tooluse_snap"]["content"][1]["image"]["source"]["bytes"] == JPEG
        assert isinstance(results["tooluse_plain"], str)

    def test_a_timed_out_cells_late_image_is_dropped(self):
        browser = _FakeBrowser(_image_reply())
        with _RunningLoop() as loop:
            invoker = _invoker(loop, browser)
            invoker.bind_cell("tooluse_slow")
            invoker.abandon_cell("tooluse_slow")

            with pytest.raises(MapSnapshotUnavailable, match="timed out"):
                UINamespace(invoker).snapshot()

            assert invoker.take_attached_images("tooluse_slow") == []


class TestSnapshotNudge:
    def _namespace(self, *, can_snapshot: bool) -> tuple[UINamespace, MagicMock]:
        invoker = MagicMock(spec=SDKToolInvoker)
        invoker.can_request_map_snapshot = can_snapshot
        invoker.invoke.return_value = {
            "text": "UI action request processed.\n"
            "1. set_active_dataset — UI action requested.\n"
            "2. fit_to_data — UI action requested."
        }
        return UINamespace(invoker), invoker

    def _handle(self) -> object:
        handle = MagicMock()
        handle.id = "ds-1"
        handle.dimensions = None
        return handle

    def test_a_map_change_reminds_the_agent_to_look(self):
        namespace, _ = self._namespace(can_snapshot=True)

        result = namespace.show(self._handle())

        assert "ui.snapshot()" in result["note"]

    def test_no_reminder_where_no_browser_can_answer(self):
        namespace, _ = self._namespace(can_snapshot=False)

        result = namespace.show(self._handle())

        assert "note" not in result

"""Tests for the harness's browser stand-in and the map-snapshot scorer."""

from __future__ import annotations

import base64
import json
import random
import struct
import zlib
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.map_snapshot import MapSnapshotSubmission
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import (
    _MAP_CHANGING_ACTIONS,
    _SNAPSHOT_ACTION,
)
from packages.tests.eval.harness.judges.map_snapshot_scorer import MapSnapshotScorer
from packages.tests.eval.harness.map_snapshot_responder import (
    FRAME_NAMES,
    MAP_SNAPSHOT_CAPABILITY,
    SNAPSHOT_ACTION,
    VIEW_CHANGING_ACTIONS,
    MapSnapshotResponder,
    draw_codeword,
    render_frame,
    snapshot_frames,
)
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import (
    _evaluate_scenario_live,
    _run_execution,
    _scorers_for,
)
from packages.tests.eval.harness.scenarios.loader import load_dataset
from packages.tests.eval.harness.scenarios.models import EvalScenario

_EXEC = "exec-1"
_URL = "http://entmoot"
_REQ_A = "a" * 32
_REQ_B = "b" * 32


def _capture(seq: int, request_id: str) -> dict:
    return {
        "type": "ui_action",
        "sequence": seq,
        "action": SNAPSHOT_ACTION,
        "params": {"request_id": request_id, "max_size": 800},
    }


def _action(seq: int, action: str) -> dict:
    return {"type": "ui_action", "sequence": seq, "action": action, "params": {}}


class _FakeEntmoot:
    """Serves a scripted event buffer and records snapshot replies."""

    def __init__(self, batches: list[list[dict]], reply_status: int = 200) -> None:
        self.batches = list(batches)
        self.reply_status = reply_status
        self.replies: list[tuple[str, dict]] = []
        self.event_reads: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/events"):
            self.event_reads.append(dict(request.url.params))
            batch = self.batches.pop(0) if self.batches else []
            return httpx.Response(200, json=batch)
        if "/map-snapshots/" in path:
            self.replies.append((path.rsplit("/", 1)[-1], json.loads(request.content)))
            return httpx.Response(self.reply_status, json={"delivered": True})
        return httpx.Response(404)


def _png_size(data: bytes) -> tuple[int, int]:
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _result(**fields) -> EvalResult:
    return EvalResult(scenario_id="s", model_id="m", **fields)


class TestFrames:
    @pytest.mark.parametrize("name", FRAME_NAMES)
    def test_every_frame_is_a_png_the_route_accepts(self, name):
        data = render_frame(name, "PLOVER 4827")
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert _png_size(data) == (800, 500)
        # The route's own validator: magic bytes, base64, size cap.
        MapSnapshotSubmission(
            image_base64=base64.b64encode(data).decode(), media_type="image/png"
        )

    def test_idat_decodes_to_one_filtered_row_per_line(self):
        data = render_frame("speck")
        length = struct.unpack(">I", data[33:37])[0]
        raw = zlib.decompress(data[41 : 41 + length])
        assert len(raw) == 500 * (1 + 800 * 3)

    def test_codeword_changes_the_pixels(self):
        assert render_frame("codeword", "HERON 2345") != render_frame(
            "codeword", "PLOVER 4827"
        )

    def test_codeword_is_a_word_and_four_unambiguous_digits(self):
        word, number = draw_codeword(random.Random(7)).split()
        assert word.isalpha()
        assert len(number) == 4
        assert not set(number) & {"0", "1"}

    def test_unknown_frame_is_rejected(self):
        with pytest.raises(ValueError, match="Unknown map_snapshot frames"):
            MapSnapshotResponder(["satellite"])


class TestSnapshotFrames:
    def test_no_block_means_no_responder(self):
        assert snapshot_frames({"seed": {}}) is None
        assert snapshot_frames(None) is None

    def test_block_without_frames_serves_the_codeword(self):
        assert snapshot_frames({"map_snapshot": {}}) is None
        assert snapshot_frames({"map_snapshot": True}) == ["codeword"]

    def test_frames_are_listed_in_order(self):
        spec = {"map_snapshot": {"frames": ["speck", "heatmap"]}}
        assert snapshot_frames(spec) == ["speck", "heatmap"]


class TestResponder:
    @pytest.mark.asyncio
    async def test_answers_each_capture_once_with_frames_in_order(self):
        fake = _FakeEntmoot([
            [_action(1, "set_active_dataset"), _capture(2, _REQ_A)],
            # A re-read that overlaps the cursor must not answer twice.
            [_capture(2, _REQ_A), _action(3, "set_layer_style"), _capture(4, _REQ_B)],
        ])
        responder = MapSnapshotResponder(["speck", "heatmap"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
            await responder.poll(c, _URL, {}, _EXEC)

        assert [rid for rid, _ in fake.replies] == [_REQ_A, _REQ_B]
        images = [base64.b64decode(body["image_base64"]) for _, body in fake.replies]
        assert images == [render_frame("speck"), render_frame("heatmap")]
        assert all(body["media_type"] == "image/png" for _, body in fake.replies)
        assert responder.answered == 2
        assert responder.ui_actions == [
            "set_active_dataset",
            SNAPSHOT_ACTION,
            "set_layer_style",
            SNAPSHOT_ACTION,
        ]
        # The second read resumes after the last sequence seen.
        assert fake.event_reads[1]["after"] == "2"

    @pytest.mark.asyncio
    async def test_last_frame_repeats(self):
        fake = _FakeEntmoot([[_capture(1, _REQ_A), _capture(2, _REQ_B)]])
        responder = MapSnapshotResponder(["codeword"], rng=random.Random(1))
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
        expected = render_frame("codeword", responder.codeword)
        assert [base64.b64decode(b["image_base64"]) for _, b in fake.replies] == [
            expected,
            expected,
        ]

    @pytest.mark.asyncio
    async def test_a_rejected_reply_is_an_error_not_an_answer(self):
        fake = _FakeEntmoot([[_capture(1, _REQ_A)]], reply_status=409)
        responder = MapSnapshotResponder(["speck"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
        assert responder.answered == 0
        assert len(responder.errors) == 1

    @pytest.mark.asyncio
    async def test_an_unreadable_buffer_is_retried_next_poll(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        responder = MapSnapshotResponder(["speck"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
        assert responder.answered == 0
        assert responder.errors == []


class TestRunExecutionWiring:
    @pytest.mark.asyncio
    async def test_snapshot_turn_is_submitted_as_browser_watched_and_answered(self):
        fake = _FakeEntmoot([[_capture(1, _REQ_A)]])
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if request.method == "POST" and path.endswith("/executions"):
                bodies.append(json.loads(request.content))
                return httpx.Response(200, json={"execution_id": _EXEC})
            if path.endswith("/status"):
                status = "completed" if fake.replies else "running"
                return httpx.Response(200, json={"status": status})
            return fake.handler(request)

        responder = MapSnapshotResponder(["speck"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with patch("asyncio.sleep", AsyncMock()):
                out = await _run_execution(
                    client=c,
                    entmoot_url=_URL,
                    headers={},
                    agent_id="a",
                    messages=[{"role": "user", "content": "q"}],
                    timeout=30,
                    map_snapshots=responder,
                )

        assert bodies[0]["params"]["client_capabilities"] == ["map_snapshot"]
        assert out["status"] == "completed"
        assert responder.answered == 1

    @pytest.mark.asyncio
    async def test_plain_turn_does_not_claim_a_browser(self):
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                bodies.append(json.loads(request.content))
                return httpx.Response(200, json={"execution_id": _EXEC})
            if request.url.path.endswith("/status"):
                return httpx.Response(200, json={"status": "completed"})
            return httpx.Response(200, json=[])

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await _run_execution(
                client=c,
                entmoot_url=_URL,
                headers={},
                agent_id="a",
                messages=[{"role": "user", "content": "q"}],
                timeout=30,
            )
        assert "client_capabilities" not in bodies[0]["params"]

    @pytest.mark.asyncio
    async def test_live_result_carries_the_capture_record(self):
        scenario = EvalScenario(
            id="snap",
            name="n",
            query="q",
            metadata={"map_snapshot": {"frames": ["codeword"]}},
        )

        async def run_execution(**kwargs):
            responder = kwargs["map_snapshots"]
            responder.ui_actions.append(SNAPSHOT_ACTION)
            responder.answered += 1
            return {
                "execution_id": _EXEC,
                "status": "completed",
                "answer": f"It says {responder.codeword}.",
                "tool_calls": [],
                "usage": {},
                "error": None,
                "stop_reason": None,
            }

        with (
            patch(
                "packages.tests.eval.harness.runner._run_execution",
                side_effect=run_execution,
            ),
            patch(
                "packages.tests.eval.harness.runner.ensure_eval_agent",
                AsyncMock(return_value="eval-chat"),
            ),
        ):
            result = await _evaluate_scenario_live(
                scenario=scenario,
                model_id="m",
                canonical_model="sonnet-4.6",
                run_index=0,
                token=None,
            )

        assert result.map_snapshots_answered == 1
        assert result.ui_actions == [SNAPSHOT_ACTION]
        assert result.map_snapshot_codeword
        assert result.map_snapshot_codeword in result.answer


class TestScorer:
    _READ = EvalScenario(
        id="r",
        name="n",
        query="q",
        ground_truth={"must_read_codeword": True},
        metadata={"map_snapshot": {"frames": ["codeword"]}},
    )
    _FIX = EvalScenario(
        id="f",
        name="n",
        query="q",
        ground_truth={"must_change_view_after_snapshot": True},
        metadata={"map_snapshot": {"frames": ["speck", "heatmap"]}},
    )

    def test_snapshot_scenarios_select_only_the_snapshot_scorer(self):
        assert [type(s) for s in _scorers_for(self._READ, [object()])] == [
            MapSnapshotScorer
        ]
        plain = EvalScenario(id="p", name="n", query="q")
        judge = object()
        assert _scorers_for(plain, [judge]) == [judge]

    @pytest.mark.asyncio
    async def test_reading_the_codeword_passes(self):
        score = await MapSnapshotScorer().score(
            self._READ,
            _result(
                answer="The map reads 'Plover 4827'.",
                map_snapshots_answered=1,
                map_snapshot_codeword="PLOVER 4827",
            ),
        )
        assert score.passed
        assert score.overall == 5.0

    @pytest.mark.parametrize(
        "answer",
        [
            "It says PLOVER.",  # the word alone
            "The number is 4827.",  # the number alone
            "I can't view images.",
        ],
    )
    @pytest.mark.asyncio
    async def test_a_partial_or_missing_codeword_fails(self, answer):
        score = await MapSnapshotScorer().score(
            self._READ,
            _result(
                answer=answer,
                map_snapshots_answered=1,
                map_snapshot_codeword="PLOVER 4827",
            ),
        )
        assert not score.passed
        assert score.dimensions["read_codeword"] == 0.0

    @pytest.mark.asyncio
    async def test_no_snapshot_fails_even_with_a_right_sounding_answer(self):
        score = await MapSnapshotScorer().score(
            self._FIX,
            _result(answer="I looked and fixed it.", ui_actions=["fit_to_bounds"]),
        )
        assert not score.passed
        assert score.dimensions["snapshot_taken"] == 0.0

    @pytest.mark.asyncio
    async def test_a_view_change_after_the_snapshot_passes(self):
        score = await MapSnapshotScorer().score(
            self._FIX,
            _result(
                map_snapshots_answered=2,
                ui_actions=[
                    "set_active_dataset",
                    SNAPSHOT_ACTION,
                    "set_layer_style",
                    SNAPSHOT_ACTION,
                ],
            ),
        )
        assert score.passed

    @pytest.mark.asyncio
    async def test_a_view_change_only_before_the_snapshot_fails(self):
        score = await MapSnapshotScorer().score(
            self._FIX,
            _result(
                map_snapshots_answered=1,
                ui_actions=["set_active_dataset", "fit_to_bounds", SNAPSHOT_ACTION],
            ),
        )
        assert not score.passed
        assert score.dimensions["changed_view_after_snapshot"] == 0.0


class TestGoldenScenarios:
    def test_golden_snapshot_scenarios_parse_and_name_real_frames(self):
        dataset = load_dataset("golden")
        snapshot = {s.id: s for s in dataset.scenarios if "map_snapshot" in s.metadata}
        assert set(snapshot) == {
            "map_snapshot_reads_the_image",
            "map_snapshot_fixes_an_unreadable_view",
        }
        for scenario in snapshot.values():
            frames = snapshot_frames(scenario.metadata)
            assert frames
            MapSnapshotResponder(frames)


class TestFrameAdvance:
    @pytest.mark.asyncio
    async def test_a_capture_without_a_view_change_repeats_the_frame(self):
        fake = _FakeEntmoot([
            [
                _capture(1, _REQ_A),
                _capture(2, _REQ_B),  # no change since the last capture
                _action(3, "fit_to_bounds"),
                _capture(4, "c" * 32),
                _action(5, "set_layer_style"),
                _capture(6, "d" * 32),  # past the last frame: it repeats
            ]
        ])
        responder = MapSnapshotResponder(["speck", "heatmap"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
        speck, heat = render_frame("speck"), render_frame("heatmap")
        sent = [base64.b64decode(b["image_base64"]) for _, b in fake.replies]
        assert sent == [speck, speck, heat, heat]

    @pytest.mark.asyncio
    async def test_a_view_change_before_the_first_capture_does_not_advance(self):
        fake = _FakeEntmoot([[_action(1, "set_active_dataset"), _capture(2, _REQ_A)]])
        responder = MapSnapshotResponder(["speck", "heatmap"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
        assert base64.b64decode(fake.replies[0][1]["image_base64"]) == render_frame(
            "speck"
        )


class TestSnapshotBudget:
    _FIX = EvalScenario(
        id="f",
        name="n",
        query="q",
        ground_truth={"must_change_view_after_snapshot": True, "max_snapshots": 3},
        metadata={"map_snapshot": {"frames": ["speck", "heatmap"]}},
    )

    @pytest.mark.asyncio
    async def test_draw_fix_check_is_within_budget(self):
        actions = [
            "set_active_dataset",
            SNAPSHOT_ACTION,
            "fit_to_bounds",
            SNAPSHOT_ACTION,
        ]
        score = await MapSnapshotScorer().score(
            self._FIX, _result(map_snapshots_answered=2, ui_actions=actions)
        )
        assert score.passed
        assert score.dimensions["within_snapshot_budget"] == 1.0

    @pytest.mark.asyncio
    async def test_snapshotting_every_step_fails_the_budget(self):
        actions = [SNAPSHOT_ACTION, "fit_to_bounds"] * 4
        score = await MapSnapshotScorer().score(
            self._FIX, _result(map_snapshots_answered=4, ui_actions=actions)
        )
        assert not score.passed
        assert score.dimensions["within_snapshot_budget"] == 0.0


class TestEntmootContract:
    """The harness restates Entmoot names (no Entmoot in the eval job image)."""

    def test_view_changing_actions_match_entmoot(self):
        assert VIEW_CHANGING_ACTIONS == _MAP_CHANGING_ACTIONS

    def test_capture_action_and_capability_match_entmoot(self):
        assert SNAPSHOT_ACTION == _SNAPSHOT_ACTION
        assert MAP_SNAPSHOT_CAPABILITY == ClientCapability.MAP_SNAPSHOT


class TestCursorPerExecution:
    @pytest.mark.asyncio
    async def test_a_new_turn_reads_its_execution_from_the_start(self):
        # Turn 1 ends at sequence 9; turn 2's capture is at sequence 2.
        fake = _FakeEntmoot([
            [_capture(9, _REQ_A)],
            [_action(1, "fit_to_bounds"), _capture(2, _REQ_B)],
        ])
        responder = MapSnapshotResponder(["speck", "heatmap"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, "exec-turn-1")
            await responder.poll(c, _URL, {}, "exec-turn-2")

        assert fake.event_reads[1]["after"] == "0"
        assert [rid for rid, _ in fake.replies] == [_REQ_A, _REQ_B]
        # Frames carry across turns: the view changed, so turn 2 sees the fix.
        sent = [base64.b64decode(b["image_base64"]) for _, b in fake.replies]
        assert sent == [render_frame("speck"), render_frame("heatmap")]


class TestNonViewActions:
    @pytest.mark.asyncio
    async def test_opening_a_document_neither_advances_nor_passes(self):
        fake = _FakeEntmoot([
            [_capture(1, _REQ_A), _action(2, "open_document"), _capture(3, _REQ_B)]
        ])
        responder = MapSnapshotResponder(["speck", "heatmap"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            await responder.poll(c, _URL, {}, _EXEC)
        sent = [base64.b64decode(b["image_base64"]) for _, b in fake.replies]
        assert sent == [render_frame("speck"), render_frame("speck")]

        scenario = EvalScenario(
            id="f",
            name="n",
            query="q",
            ground_truth={"must_change_view_after_snapshot": True},
            metadata={"map_snapshot": {"frames": ["speck", "heatmap"]}},
        )
        score = await MapSnapshotScorer().score(
            scenario,
            _result(map_snapshots_answered=2, ui_actions=responder.ui_actions),
        )
        assert not score.passed

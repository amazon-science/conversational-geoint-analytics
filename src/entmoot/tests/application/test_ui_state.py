"""The per-execution map state the browser reports and ui.state() reads."""

from __future__ import annotations

import asyncio
import json

import pytest

from fangorn.entmoot.application.local_tools.handler import LocalToolHandler
from fangorn.entmoot.application.local_tools.map_state import NO_BROWSER_STATE
from fangorn.entmoot.application.ui_state import (
    UI_STATE_TTL_MARGIN_SECONDS,
    UIStateService,
    ui_state_ttl,
)
from fangorn.entmoot.domain.models.map_state import (
    MapLayerState,
    MapViewportState,
    UIStateSnapshot,
)
from fangorn.heartwood import RequestContext

_TTL = 3600


class _MemoryKV:
    """The slice of IKeyValueStore the service uses, in memory."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.values[key] = value
        self.ttls[key] = ttl


def _snapshot(*dataset_ids: str, loading: bool = False) -> UIStateSnapshot:
    layers = [
        MapLayerState(dataset_id=d, feature_count=10, loading=loading)
        for d in dataset_ids
    ]
    return UIStateSnapshot(maps=[MapViewportState(viewport_id="vp", layers=layers)])


def _context() -> RequestContext:
    return RequestContext(
        workspace_id="ws",
        principal_id="u",
        auth_token="t",
        scopes=["read", "write", "execute"],
    )


def _handler(kv: _MemoryKV) -> LocalToolHandler:
    return LocalToolHandler(object(), object(), valkey=kv)  # type: ignore[arg-type]


async def _get_state(kv: _MemoryKV, **args: object) -> dict:
    result = await _handler(kv).invoke(
        "entmoot-local_GetMapState", args, _context(), execution_id="exec-1"
    )
    assert not result.is_error, result.error_message
    return json.loads(result.content[0].text)


class TestUIStateService:
    @pytest.mark.asyncio
    async def test_a_report_replaces_the_seed(self):
        kv = _MemoryKV()
        service = UIStateService(kv, ttl_seconds=_TTL)

        await service.seed("exec-1", _snapshot("ds_old"))
        await service.report("exec-1", 2, _snapshot("ds_new"))
        stored = await service.load("exec-1")

        assert stored is not None
        assert stored.from_browser is True
        assert [layer.dataset_id for layer in stored.state.maps[0].layers] == ["ds_new"]
        assert kv.ttls["ui_state:exec-1"] == _TTL

    @pytest.mark.asyncio
    async def test_with_no_actions_the_seed_is_returned_at_once(self):
        kv = _MemoryKV()
        service = UIStateService(kv, ttl_seconds=_TTL)
        await service.seed("exec-1", _snapshot("ds", loading=True))
        started = asyncio.get_running_loop().time()

        stored, current = await service.wait_for("exec-1", 0, timeout=5)

        assert stored is not None and current is False
        assert asyncio.get_running_loop().time() - started < 1

    @pytest.mark.asyncio
    async def test_wait_returns_once_the_browser_covers_every_action(self):
        kv = _MemoryKV()
        service = UIStateService(kv, ttl_seconds=_TTL)
        await service.seed("exec-1", _snapshot())

        async def browser_applies() -> None:
            await asyncio.sleep(0.05)
            await service.report("exec-1", 1, _snapshot("ds", loading=True))
            await asyncio.sleep(0.05)
            await service.report("exec-1", 2, _snapshot("ds"))

        task = asyncio.create_task(browser_applies())
        stored, current = await service.wait_for("exec-1", 2, timeout=5)
        await task

        assert current is True
        assert stored is not None and stored.applied_ui_actions == 2

    @pytest.mark.asyncio
    async def test_wait_times_out_with_what_it_has(self):
        kv = _MemoryKV()
        service = UIStateService(kv, ttl_seconds=_TTL)
        await service.seed("exec-1", _snapshot("ds"))

        stored, current = await service.wait_for("exec-1", 1, timeout=0)

        assert current is False
        assert stored is not None and stored.from_browser is False

    def test_the_ttl_outlives_the_longest_configured_execution(self):
        assert ui_state_ttl(7200, 1740) == 7200 + UI_STATE_TTL_MARGIN_SECONDS
        assert ui_state_ttl(1800, 9000.5) == 9000 + UI_STATE_TTL_MARGIN_SECONDS

    @pytest.mark.asyncio
    async def test_a_reader_cannot_write(self):
        with pytest.raises(ValueError):
            await UIStateService(_MemoryKV()).seed("exec-1", _snapshot())

    @pytest.mark.asyncio
    async def test_no_state_returns_at_once_without_waiting(self):
        started = asyncio.get_running_loop().time()

        stored, current = await UIStateService(_MemoryKV()).wait_for(
            "exec-1", 3, timeout=5
        )

        assert (stored, current) == (None, False)
        assert asyncio.get_running_loop().time() - started < 1

    @pytest.mark.asyncio
    async def test_a_corrupt_value_reads_as_absent(self):
        kv = _MemoryKV()
        kv.values["ui_state:exec-1"] = "{not json"

        assert await UIStateService(kv, ttl_seconds=_TTL).load("exec-1") is None


class TestGetMapStateTool:
    @pytest.mark.asyncio
    async def test_returns_the_browser_report_as_map_state_text(self):
        kv = _MemoryKV()
        await UIStateService(kv, ttl_seconds=_TTL).report(
            "exec-1", 3, _snapshot("ds_a", "ds_b")
        )

        data = await _get_state(kv, min_applied=3, wait_seconds=0)

        assert data["current"] is True
        assert data["text"].startswith('<map_state as_of="after your UI actions">')
        assert "1. ds_a" in data["text"] and "2. ds_b" in data["text"]
        assert set(data) == {"text", "current"}

    @pytest.mark.asyncio
    async def test_unconfirmed_state_is_flagged_as_possibly_stale(self):
        kv = _MemoryKV()
        await UIStateService(kv, ttl_seconds=_TTL).seed("exec-1", _snapshot("ds_a"))

        data = await _get_state(kv, min_applied=1, wait_seconds=0)

        assert data["current"] is False
        assert 'as_of="turn start"' in data["text"]
        assert "may be out of date" in data["text"]

    @pytest.mark.asyncio
    async def test_no_state_at_all_says_the_map_is_unknown(self):
        data = await _get_state(_MemoryKV(), wait_seconds=0)

        assert data == {"text": NO_BROWSER_STATE, "current": False}

    @pytest.mark.asyncio
    async def test_bad_arguments_are_a_tool_error(self):
        result = await _handler(_MemoryKV()).invoke(
            "entmoot-local_GetMapState",
            {"min_applied": "many"},
            _context(),
            execution_id="exec-1",
        )

        assert result.is_error

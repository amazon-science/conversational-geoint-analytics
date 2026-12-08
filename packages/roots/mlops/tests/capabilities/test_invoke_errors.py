"""Tests for invoke-time readiness retries and typed capability errors."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError
from mcp.types import TextContent

from fangorn.heartwood.exceptions import ErrorCode

_OK = {"predictions": ["clear"]}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


@pytest.fixture
def fake_clock(monkeypatch):
    """Virtual clock that only advances when ``_dynamic`` sleeps."""
    state = {"now": 1000.0}
    slept: list[float] = []

    async def _sleep(s):
        slept.append(s)
        state["now"] += s

    monkeypatch.setattr(
        "fangorn.roots.mlops.capabilities._dynamic.time.monotonic", lambda: state["now"]
    )
    monkeypatch.setattr(
        "fangorn.roots.mlops.capabilities._dynamic.asyncio.sleep", _sleep
    )
    return slept


def _status_error(code: int, text: str = "boom") -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://x")
    resp = httpx.Response(code, text=text, request=req)
    return httpx.HTTPStatusError(text, request=req, response=resp)


def _connect_error() -> httpx.ConnectError:
    return httpx.ConnectError("refused", request=httpx.Request("POST", "http://x"))


def _error_code(exc: McpError) -> str:
    return json.loads(exc.error.message)["error_code"]


async def _invoke(predict: MagicMock, **arguments: object) -> list[TextContent]:
    from fangorn.roots.mlops.capabilities._dynamic import build_capability_tool
    from fangorn.roots.mlops.capabilities.store import Capability

    cap = Capability(
        id="cap-1",
        workspace_id="ws-A",
        name="classify_weather",
        endpoint_name="mlops-serve-classify-weather",
        model_name="m",
        model_ref=None,
        description="d",
        instructions="i",
        input_schema={
            "type": "object",
            "properties": {"temperature": {"type": "number"}},
        },
        output_schema={},
        dataset_ids=[],
    )
    verifier = MagicMock(verify_belongs_to=AsyncMock())
    tool = build_capability_tool(cap, predict, verifier)
    with patch(
        "fangorn.roots.mlops.capabilities._dynamic.require_request_context",
        return_value=MagicMock(),
    ):
        return await tool.fn(MagicMock(), **arguments)


class TestClassifyPredictError:
    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (_connect_error(), ErrorCode.CAPABILITY_NOT_READY),
            (httpx.ConnectTimeout("slow"), ErrorCode.CAPABILITY_NOT_READY),
            (_status_error(503), ErrorCode.CAPABILITY_NOT_READY),
            (_status_error(404), ErrorCode.CAPABILITY_NOT_READY),
            (httpx.RemoteProtocolError("gone"), ErrorCode.CAPABILITY_MODEL_ERROR),
            (httpx.ReadError("reset"), ErrorCode.CAPABILITY_MODEL_ERROR),
            (httpx.DecodingError("garbled"), ErrorCode.CAPABILITY_MODEL_ERROR),
            (_status_error(400), ErrorCode.CAPABILITY_INPUT_ERROR),
            (_status_error(422), ErrorCode.CAPABILITY_INPUT_ERROR),
            (_status_error(500), ErrorCode.CAPABILITY_MODEL_ERROR),
            (_status_error(504), ErrorCode.CAPABILITY_TIMEOUT),
            (httpx.ReadTimeout("slow"), ErrorCode.CAPABILITY_TIMEOUT),
        ],
    )
    def test_maps_failure_to_code(self, error, expected):
        from fangorn.roots.mlops.capabilities._dynamic import classify_predict_error

        assert classify_predict_error(error) == expected


class TestPredictUntilReady:
    @pytest.mark.asyncio
    async def test_retries_not_ready_until_the_predictor_answers(self, fake_clock):
        from fangorn.roots.mlops.capabilities._dynamic import predict_until_ready

        predict = MagicMock()
        predict.predict = AsyncMock(
            side_effect=[_connect_error(), _status_error(503), _OK]
        )

        result = await predict_until_ready(
            predict=predict,
            endpoint_name="ep",
            body={},
            content_type="application/json",
            ready_timeout_s=10.0,
        )

        assert result == _OK
        assert predict.predict.await_count == 3
        assert fake_clock == [0.5, 0.5]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            _status_error(500),
            _status_error(400),
            httpx.ReadTimeout("slow"),
            httpx.DecodingError("garbled"),
        ],
    )
    async def test_does_not_retry_a_request_the_predictor_answered(
        self, fake_clock, error
    ):
        from fangorn.roots.mlops.capabilities._dynamic import predict_until_ready

        predict = MagicMock()
        predict.predict = AsyncMock(side_effect=error)

        with pytest.raises(type(error)):
            await predict_until_ready(
                predict=predict,
                endpoint_name="ep",
                body={},
                content_type="application/json",
                ready_timeout_s=10.0,
            )

        predict.predict.assert_awaited_once()
        assert fake_clock == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cut_off",
        [
            httpx.RemoteProtocolError("Server disconnected"),
            httpx.ReadError("Connection reset by peer"),
            httpx.WriteError("Broken pipe"),
        ],
        ids=["disconnected", "reset", "broken-pipe"],
    )
    async def test_a_cut_off_response_is_sent_again_once(self, fake_clock, cut_off):
        """A pod drained mid-request: another replica answers the retry."""
        from fangorn.roots.mlops.capabilities._dynamic import predict_until_ready

        predict = MagicMock()
        predict.predict = AsyncMock(side_effect=[cut_off, _OK])

        result = await predict_until_ready(
            predict=predict,
            endpoint_name="ep",
            body={},
            content_type="application/json",
            ready_timeout_s=10.0,
        )

        assert result == _OK
        assert predict.predict.await_count == 2

    @pytest.mark.asyncio
    async def test_a_second_cut_off_is_not_retried(self, fake_clock):
        """A payload that kills its predictor must not take down every replica."""
        from fangorn.roots.mlops.capabilities._dynamic import predict_until_ready

        predict = MagicMock()
        predict.predict = AsyncMock(
            side_effect=[
                httpx.RemoteProtocolError("Server disconnected"),
                _connect_error(),
                httpx.RemoteProtocolError("Server disconnected"),
                _OK,
            ]
        )

        with pytest.raises(httpx.RemoteProtocolError):
            await predict_until_ready(
                predict=predict,
                endpoint_name="ep",
                body={},
                content_type="application/json",
                ready_timeout_s=10.0,
            )
        assert predict.predict.await_count == 3

    @pytest.mark.asyncio
    async def test_a_cut_off_is_not_retried_without_time_left(self, fake_clock):
        from fangorn.roots.mlops.capabilities._dynamic import predict_until_ready

        predict = MagicMock()
        predict.predict = AsyncMock(
            side_effect=[httpx.RemoteProtocolError("Server disconnected"), _OK]
        )

        with pytest.raises(httpx.RemoteProtocolError):
            await predict_until_ready(
                predict=predict,
                endpoint_name="ep",
                body={},
                content_type="application/json",
                ready_timeout_s=0.0,
            )
        predict.predict.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_gives_up_when_the_deadline_passes(self, fake_clock):
        from fangorn.roots.mlops.capabilities._dynamic import predict_until_ready

        predict = MagicMock()
        predict.predict = AsyncMock(side_effect=_connect_error())

        with pytest.raises(httpx.ConnectError):
            await predict_until_ready(
                predict=predict,
                endpoint_name="ep",
                body={},
                content_type="application/json",
                ready_timeout_s=2.0,
            )

        assert sum(fake_clock) == pytest.approx(2.0)
        assert predict.predict.await_count == 5


class TestHandlerRaisesTypedErrors:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (_status_error(500), ErrorCode.CAPABILITY_MODEL_ERROR),
            (_status_error(422), ErrorCode.CAPABILITY_INPUT_ERROR),
            (_connect_error(), ErrorCode.CAPABILITY_NOT_READY),
            (httpx.RemoteProtocolError("gone"), ErrorCode.CAPABILITY_MODEL_ERROR),
            (httpx.ReadTimeout("slow"), ErrorCode.CAPABILITY_TIMEOUT),
        ],
    )
    async def test_invocation_failure_carries_its_code(
        self, fake_clock, error, expected
    ):
        predict = MagicMock()
        predict.predict = AsyncMock(side_effect=error)

        with pytest.raises(McpError) as raised:
            await _invoke(predict, temperature=22.1)

        assert _error_code(raised.value) == expected.value

    @pytest.mark.asyncio
    async def test_input_the_transport_cannot_shape_is_an_input_error(self):
        predict = MagicMock()
        predict.predict = AsyncMock()

        with pytest.raises(McpError) as raised:
            await _invoke(predict)

        assert _error_code(raised.value) == ErrorCode.CAPABILITY_INPUT_ERROR.value
        predict.predict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_retries_on_the_configured_interval(self, fake_clock, monkeypatch):
        from fangorn.roots.mlops.capabilities.app import config

        monkeypatch.setattr(config, "invoke_ready_timeout", 2.0)
        monkeypatch.setattr(config, "invoke_poll_interval", 1.0)
        predict = MagicMock()
        predict.predict = AsyncMock(side_effect=_connect_error())

        with pytest.raises(McpError):
            await _invoke(predict, temperature=22.1)

        assert fake_clock == [1.0, 1.0]

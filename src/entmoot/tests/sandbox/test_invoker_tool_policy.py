"""Platform tool rate limits at the SDK invoker.

Each call is charged to the principal's shared allowances (per tool, per server,
global) before the gateway is reached. A cached replay reaches no backend, so it
is not charged.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.tool_policy import ToolPolicyEnforcer
from fangorn.entmoot.domain.models.tool_controls import (
    ToolControlSettings,
    ToolRateLimit,
)
from fangorn.entmoot.domain.tool_policy import ToolRateLimitedError
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import ToolInvocationResult


class FakeStore:
    def __init__(self, settings: ToolControlSettings) -> None:
        self.settings = settings

    async def get(self) -> ToolControlSettings:
        return self.settings


class FakeCounter:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def increment(self, key: str, *, ttl_seconds: int) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    event_loop = asyncio.new_event_loop()
    thread = threading.Thread(target=event_loop.run_forever, daemon=True)
    thread.start()
    yield event_loop
    event_loop.call_soon_threadsafe(event_loop.stop)
    thread.join(timeout=5)
    event_loop.close()


def _context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id="ws-1",
        auth_token="tok",
        execution_id="exec-9",
    )


def _gateway() -> MagicMock:
    gateway = MagicMock()
    gateway.invoke_tool = AsyncMock(
        return_value=ToolInvocationResult(content=[], is_error=False)
    )
    return gateway


def _invoker(loop, gateway, *, per_minute=100, servers=None, tools=None):
    settings = ToolControlSettings(
        rate_limit=ToolRateLimit(calls_per_minute=per_minute),
        server_rate_limits=servers or {},
        tool_rate_limits=tools or {},
    )
    policy = ToolPolicyEnforcer(FakeStore(settings), FakeCounter())
    return SDKToolInvoker(gateway, loop, request_context=_context(), tool_policy=policy)


class TestRateLimit:
    def test_calls_over_the_allowance_are_refused_without_reaching_the_gateway(
        self, loop
    ):
        gateway = _gateway()
        invoker = _invoker(loop, gateway, per_minute=2)
        invoker.invoke("roots-geospatial-ogc_Query", {"n": 1})
        invoker.invoke("roots-geospatial-ogc_Query", {"n": 2})
        with pytest.raises(ToolRateLimitedError, match="rate limit"):
            invoker.invoke("roots-geospatial-ogc_Query", {"n": 3})
        assert gateway.invoke_tool.call_count == 2

    def test_allowance_is_shared_across_invokers_of_one_principal(self, loop):
        gateway = _gateway()
        settings = ToolControlSettings(rate_limit=ToolRateLimit(calls_per_minute=1))
        policy = ToolPolicyEnforcer(FakeStore(settings), FakeCounter())
        first = SDKToolInvoker(
            gateway, loop, request_context=_context(), tool_policy=policy
        )
        second = SDKToolInvoker(
            gateway, loop, request_context=_context(), tool_policy=policy
        )
        first.invoke("roots-geospatial-ogc_Query", {})
        with pytest.raises(ToolRateLimitedError):
            second.invoke("roots-geospatial-ogc_Query", {"other": True})

    def test_tool_and_server_limits_refuse_before_the_gateway(self, loop):
        gateway = _gateway()
        invoker = _invoker(
            loop,
            gateway,
            servers={"roots-geospatial-ogc": 2},
            tools={"roots-geospatial-ogc_Slow": 1},
        )
        invoker.invoke("roots-geospatial-ogc_Slow", {"n": 1})
        with pytest.raises(
            ToolRateLimitedError, match="tool 'roots-geospatial-ogc_Slow'"
        ):
            invoker.invoke("roots-geospatial-ogc_Slow", {"n": 2})
        # The call the tool limit refused did not spend the server's allowance.
        invoker.invoke("roots-geospatial-ogc_Fast", {"n": 1})
        with pytest.raises(ToolRateLimitedError, match="server 'roots-geospatial-ogc'"):
            invoker.invoke("roots-geospatial-ogc_Fast", {"n": 2})
        assert gateway.invoke_tool.call_count == 2

    def test_a_refusal_is_logged_with_the_ids_that_tie_it_to_the_execution(self, loop):
        invoker = _invoker(loop, _gateway(), tools={"roots-geospatial-ogc_Slow": 1})
        invoker.invoke("roots-geospatial-ogc_Slow", {"n": 1})
        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.invoker.logger") as log:
            with pytest.raises(ToolRateLimitedError):
                invoker.invoke("roots-geospatial-ogc_Slow", {"n": 2})
        log.warning.assert_called_once()
        message, fields = log.warning.call_args.args[0], log.warning.call_args.kwargs
        assert message == "Tool-call rate limit reached"
        assert fields == {
            "tool": "roots-geospatial-ogc_Slow",
            "scope": "tool 'roots-geospatial-ogc_Slow'",
            "limit": 1,
            "workspace_id": "ws-1",
            "principal_id": "user-1",
            "execution_id": "exec-9",
        }

    def test_a_slow_counter_does_not_turn_into_a_refusal(self, loop):
        class HangingCounter:
            async def increment(self, key: str, *, ttl_seconds: int) -> int:
                await asyncio.sleep(30)
                return 0

        gateway = _gateway()
        settings = ToolControlSettings(rate_limit=ToolRateLimit(calls_per_minute=1))
        policy = ToolPolicyEnforcer(
            FakeStore(settings), HangingCounter(), counter_timeout_s=0.05
        )
        invoker = SDKToolInvoker(
            gateway, loop, request_context=_context(), tool_policy=policy
        )
        with patch("fangorn.entmoot.application.tool_policy.logger"):
            invoker.invoke("roots-geospatial-ogc_Query", {"n": 1})
        gateway.invoke_tool.assert_called_once()

    def test_polling_tools_are_not_charged(self, loop):
        gateway = _gateway()
        invoker = _invoker(loop, gateway, per_minute=1)
        for _ in range(5):
            invoker.invoke("roots-mlops-training_GetTrainingJobStatus", {"job": "j"})
        assert gateway.invoke_tool.call_count == 5

    def test_no_policy_means_no_controls(self, loop):
        gateway = _gateway()
        invoker = SDKToolInvoker(gateway, loop, request_context=_context())
        invoker.invoke("roots-geospatial-esri_Query", {})
        gateway.invoke_tool.assert_called_once()

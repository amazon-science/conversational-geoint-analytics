"""Static tests for ``timed_step`` in ``fixtures/steps.py``. No cluster."""

from __future__ import annotations

import re

import httpx
import pytest
from fixtures.steps import StepTimeoutError, timed_step

pytestmark = [pytest.mark.static, pytest.mark.asyncio]


class TestTimedStep:
    async def test_names_server_tool_step_and_elapsed(self):
        with pytest.raises(StepTimeoutError) as raised:
            async with timed_step(
                "REST invoke", server="roots-geospatial-esri-1", tool="ASAMeventsV1"
            ):
                raise httpx.ReadTimeout("timed out")
        message = str(raised.value)
        assert re.fullmatch(
            r"roots-geospatial-esri-1/ASAMeventsV1: REST invoke timed out after \d+\.\ds "
            r"\(httpx\.ReadTimeout: timed out\)",
            message,
        ), message
        assert isinstance(raised.value.__cause__, httpx.ReadTimeout)

    async def test_step_alone_when_no_server(self):
        with pytest.raises(StepTimeoutError, match=r"^read catalogue entry timed"):
            async with timed_step("read catalogue entry"):
                raise httpx.PoolTimeout("")

    async def test_wraps_an_asyncio_timeout(self):
        with pytest.raises(StepTimeoutError, match=r"builtins\.TimeoutError\)$"):
            async with timed_step("MCP call", server="s", tool="t"):
                raise TimeoutError

    async def test_finds_a_timeout_inside_an_exception_group(self):
        with pytest.raises(StepTimeoutError, match="httpx.ReadTimeout"):
            async with timed_step("MCP call", server="s", tool="t"):
                raise ExceptionGroup("task group", [httpx.ReadTimeout("t")])

    async def test_other_errors_pass_through_unchanged(self):
        error = httpx.ConnectError("refused")
        with pytest.raises(httpx.ConnectError) as raised:
            async with timed_step("REST invoke"):
                raise error
        assert raised.value is error

    async def test_assertions_pass_through_unchanged(self):
        with pytest.raises(AssertionError, match="status 500"):
            async with timed_step("REST invoke"):
                raise AssertionError("status 500")

    async def test_a_clean_block_is_untouched(self):
        async with timed_step("REST invoke"):
            pass

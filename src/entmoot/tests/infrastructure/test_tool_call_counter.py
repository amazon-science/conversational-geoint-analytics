"""ValkeyToolCallCounter: one MULTI/EXEC of INCR + EXPIRE on the prefixed key."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.infrastructure.clients.tool_call_counter import (
    ValkeyToolCallCounter,
)


@pytest.mark.asyncio
async def test_increment_incrs_and_arms_expiry_atomically():
    pipe = MagicMock()
    pipe.execute = AsyncMock(return_value=[7, True])
    pipeline = MagicMock()
    pipeline.__aenter__ = AsyncMock(return_value=pipe)
    pipeline.__aexit__ = AsyncMock(return_value=None)
    valkey = MagicMock()
    valkey.raw_key.side_effect = lambda key: f"entmoot:{key}"
    valkey.pipeline.return_value = pipeline

    count = await ValkeyToolCallCounter(valkey).increment(
        "toolrate:u:1", ttl_seconds=120
    )

    assert count == 7
    pipe.incr.assert_called_once_with("entmoot:toolrate:u:1")
    pipe.expire.assert_called_once_with("entmoot:toolrate:u:1", 120)

"""How the store reads a violation of the global capability name index.

Two registrations of one name in one workspace can race into the global index
instead of the ``(workspace_id, name)`` conflict target. That is not a taken
name, and only a real database race reaches it, so it is pinned here with a
fake connection.
"""

from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from fangorn.roots.mlops.capabilities.exceptions import CapabilityNameTakenError
from fangorn.roots.mlops.capabilities.store import _insert_owned


def _conn(owner: dict[str, str] | None) -> MagicMock:
    """A connection whose insert violates the global index; ``owner`` holds it."""
    violation = asyncpg.UniqueViolationError("duplicate key")
    violation.constraint_name = "uq_capabilities_canonical_name"

    @asynccontextmanager
    async def savepoint() -> Any:
        yield

    conn = MagicMock()
    conn.transaction = savepoint
    conn.fetchval = AsyncMock(side_effect=violation)
    conn.fetchrow = AsyncMock(return_value=owner)
    return conn


class TestInsertOwned:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "owner",
        [{"workspace_id": "ws-a", "name": "storm_forecast"}, None],
        ids=["same-row-raced", "owner-deleted"],
    )
    async def test_a_race_with_this_workspace_is_not_a_taken_name(self, owner):
        result = await _insert_owned(
            _conn(owner), "INSERT ...", "ws-a", "storm_forecast"
        )

        assert result is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "owner, holder",
        [
            ({"workspace_id": "ws-b", "name": "storm_forecast"}, "another workspace"),
            (
                {"workspace_id": "ws-a", "name": "storm-forecast"},
                "'storm-forecast' in this workspace",
            ),
        ],
        ids=["other-workspace", "other-spelling"],
    )
    async def test_another_owner_is_a_taken_name(self, owner, holder):
        with pytest.raises(CapabilityNameTakenError, match=holder):
            await _insert_owned(_conn(owner), "INSERT ...", "ws-a", "storm_forecast")

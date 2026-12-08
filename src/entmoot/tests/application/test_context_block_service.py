"""ContextBlockService: the budget it hands the store, and the effective set."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.context_blocks import ContextBlockService
from fangorn.entmoot.domain.interfaces.context_block_store import (
    ContextBlockNotFoundError,
)
from fangorn.entmoot.domain.models.context_block import (
    ContextBlock,
    ContextBlockCreate,
    ContextBlockPatch,
)


def _block(block_id: str, body: str, *, enabled: bool = True) -> ContextBlock:
    now = datetime(2026, 10, 23, tzinfo=UTC)
    return ContextBlock(
        id=block_id,
        title=block_id,
        body=body,
        enabled=enabled,
        revision=1,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def store() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def service(store) -> ContextBlockService:
    return ContextBlockService(store, max_chars=10)


class TestWrites:
    """The budget is enforced by the store, atomically with the write (see
    tests/db); the service hands it the configured limit."""

    async def test_create_carries_the_budget(self, service, store):
        block = ContextBlockCreate(title="t", body="y" * 4)
        await service.create(block, actor="admin")
        store.create.assert_awaited_once_with(
            block, updated_by="admin", max_enabled_chars=10
        )

    async def test_update_carries_only_the_patched_fields_and_the_budget(
        self, service, store
    ):
        await service.update(
            "a", ContextBlockPatch(expected_revision=1, enabled=False), actor="a"
        )
        store.update.assert_awaited_once_with(
            "a",
            {"enabled": False},
            expected_revision=1,
            updated_by="a",
            max_enabled_chars=10,
        )


class TestReads:
    async def test_effective_is_the_stores_enabled_set(self, service, store):
        """Ordering and the enabled filter are the store's; see tests/db."""
        store.list_enabled.return_value = [_block("a", "1"), _block("c", "3")]
        assert [b.id for b in await service.effective("ws-1")] == ["a", "c"]

    async def test_missing_block_is_not_found(self, service, store):
        store.get.return_value = None
        with pytest.raises(ContextBlockNotFoundError):
            await service.get("nope")
        store.delete.return_value = False
        with pytest.raises(ContextBlockNotFoundError):
            await service.delete("nope")

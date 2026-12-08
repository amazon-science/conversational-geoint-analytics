"""Tests for entmoot system template seeder (Treebeard-only)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.models.agent import ExecutionMode
from fangorn.entmoot.templates.seeder import (
    _cleanup_deprecated_templates,
    get_system_templates,
    seed_system_templates,
)

# Treebeard is the only seeded system agent now (geospatial seed agent retired).
EXPECTED_TEMPLATE_COUNT = 1


@pytest.fixture
def mock_store():
    """Provide a mock agent store."""
    store = AsyncMock()
    store.get = AsyncMock(return_value=None)
    store.get_including_deleted = AsyncMock(return_value=None)
    store.save = AsyncMock()
    store.update = AsyncMock()
    store.restore = AsyncMock()
    store.delete = AsyncMock()
    store.list_agents = AsyncMock(return_value=[])
    return store


class TestGetSystemTemplates:
    def test_returns_only_treebeard(self):
        templates = get_system_templates()
        assert [t.id for t in templates] == ["treebeard"]

    def test_treebeard_is_chat_mode(self):
        (treebeard,) = get_system_templates()
        assert treebeard.execution_mode == ExecutionMode.CHAT

    def test_all_have_system_metadata(self):
        for t in get_system_templates():
            assert t.metadata.get("is_system_template") is True


class TestSeedSystemTemplates:
    @pytest.mark.asyncio
    async def test_seed_new_templates(self, mock_store):
        count = await seed_system_templates(mock_store)
        assert count == EXPECTED_TEMPLATE_COUNT
        assert mock_store.save.await_count == EXPECTED_TEMPLATE_COUNT

    @pytest.mark.asyncio
    async def test_skip_existing_up_to_date(self, mock_store):
        # Existing agent identical to the generated template → no write.
        (treebeard,) = get_system_templates()
        mock_store.get = AsyncMock(return_value=treebeard)
        count = await seed_system_templates(mock_store)
        assert count == 0
        mock_store.save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_update_changed_template(self, mock_store):
        existing = MagicMock()
        existing.system_prompt = "stale prompt"
        existing.tool_groups = []
        existing.description = "stale"
        existing.execution_mode = ExecutionMode.CHAT
        existing.model_id = "old-model"
        existing.metadata = {"is_system_template": True}
        mock_store.get = AsyncMock(return_value=existing)
        count = await seed_system_templates(mock_store)
        assert count >= 1
        mock_store.update.assert_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stale",
        [
            {"name": "Old Name"},
            {"max_iterations": 3},
            {"metadata": {"is_system_template": True, "icon": "old-icon"}},
        ],
        ids=["name", "max_iterations", "metadata"],
    )
    async def test_update_when_only_written_metadata_field_differs(
        self, mock_store, stale
    ):
        # Every field the update writes must be compared, not a subset.
        (treebeard,) = get_system_templates()
        mock_store.get = AsyncMock(return_value=treebeard.model_copy(update=stale))
        count = await seed_system_templates(mock_store)
        assert count == 1
        mock_store.update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_restore_soft_deleted_template(self, mock_store):
        mock_store.get = AsyncMock(return_value=None)
        mock_store.get_including_deleted = AsyncMock(return_value=MagicMock())
        count = await seed_system_templates(mock_store)
        assert count == EXPECTED_TEMPLATE_COUNT
        mock_store.restore.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cleanup_skipped_on_seed_failure(self, mock_store):
        mock_store.get = AsyncMock(side_effect=RuntimeError("db down"))
        await seed_system_templates(mock_store)
        # Cleanup must not run when seeding failed (avoids deleting on partial state).
        mock_store.list_agents.assert_not_awaited()


class TestCleanupDeprecated:
    @pytest.mark.asyncio
    async def test_removes_retired_geo_simple(self, mock_store):
        """A stale system template (e.g. the retired geo-simple) is deleted;
        the active treebeard is kept."""
        treebeard = MagicMock()
        treebeard.id = "treebeard"
        treebeard.metadata = {"is_system_template": True}
        geo = MagicMock()
        geo.id = "geo-simple"
        geo.metadata = {"is_system_template": True}
        user_agent = MagicMock()
        user_agent.id = "my-agent"
        user_agent.metadata = {}  # not a system template — must be untouched
        mock_store.list_agents = AsyncMock(return_value=[treebeard, geo, user_agent])

        await _cleanup_deprecated_templates(
            mock_store, active_template_ids={"treebeard"}
        )

        deleted = {c.args[0] for c in mock_store.delete.await_args_list}
        assert deleted == {"geo-simple"}

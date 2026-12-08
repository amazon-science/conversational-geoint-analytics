"""SystemPromptService: shipped fallback, validated overrides, reset, rendering."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.executors.chat.prompts_util import (
    render_chat_system_prompt,
    shipped_chat_prompt_template,
)
from fangorn.entmoot.application.system_prompt import (
    CHAT_AGENT_ID,
    InvalidPromptTemplateError,
    SystemPromptService,
    render_prompt_override,
)
from fangorn.entmoot.domain.content_limits import ContentTooLargeError
from fangorn.entmoot.domain.models.system_prompt import (
    SystemPromptOverride,
    SystemPromptReset,
    SystemPromptUpdate,
)

_SHIPPED_SHA256 = hashlib.sha256(shipped_chat_prompt_template().encode()).hexdigest()


def _override(
    template: str, revision: int = 2, based_on: str | None = _SHIPPED_SHA256
) -> SystemPromptOverride:
    return SystemPromptOverride(
        agent_id=CHAT_AGENT_ID,
        template=template,
        based_on_sha256=based_on,
        revision=revision,
        updated_at=datetime(2026, 10, 24, tzinfo=UTC),
    )


@pytest.fixture
def store() -> AsyncMock:
    store = AsyncMock()
    store.get.return_value = None
    return store


@pytest.fixture
def service(store) -> SystemPromptService:
    return SystemPromptService(store, max_chars=500)


class TestReads:
    async def test_without_an_override_the_shipped_prompt_is_revision_zero(
        self, service
    ):
        prompt = await service.get()
        assert prompt.template == shipped_chat_prompt_template()
        assert (prompt.revision, prompt.is_modified) == (0, False)

    async def test_an_override_replaces_the_shipped_prompt(self, service, store):
        store.get.return_value = _override("Today is {{ current_date }}.")
        assert (await service.get()).is_modified
        rendered = await service.render()
        assert rendered.startswith("Today is 20")
        assert "{{" not in rendered

    async def test_an_override_that_renders_blank_at_run_time_fails_loudly(
        self, service, store
    ):
        """The save-time check can pass and the render still go blank later
        (a branch on the date), so every execution re-checks rather than run
        the chat agent with no base prompt."""
        store.get.return_value = _override("{{ '' }}")
        with pytest.raises(InvalidPromptTemplateError, match="blank"):
            await service.builtin_agent(CHAT_AGENT_ID)

    async def test_an_override_saved_against_this_shipped_prompt_is_current(
        self, service, store
    ):
        store.get.return_value = _override("Mine.")
        assert not (await service.get()).shipped_template_changed

    @pytest.mark.parametrize("based_on", ["0" * 64, None], ids=["older", "unknown"])
    async def test_an_override_reports_a_changed_shipped_prompt(
        self, service, store, based_on
    ):
        """A release that changes the shipped prompt is surfaced to the admin
        instead of leaving the override silently behind it."""
        store.get.return_value = _override("Mine.", based_on=based_on)
        prompt = await service.get()
        assert prompt.is_modified
        assert prompt.shipped_template_changed

    async def test_an_override_carries_the_shipped_template_to_compare_with(
        self, service, store
    ):
        """The admin compares an override with the shipped prompt without
        resetting, which would delete the override."""
        store.get.return_value = _override("Mine.")
        prompt = await service.get()
        assert prompt.template == "Mine."
        assert prompt.shipped_template == shipped_chat_prompt_template()


class TestUpdate:
    async def test_stores_a_template_against_the_shipped_prompt(self, service, store):
        store.put.return_value = _override("Year {{ current_year }}", revision=7)
        request = SystemPromptUpdate(
            expected_revision=0, template="Year {{ current_year }}"
        )
        saved = await service.update(request, actor="admin")
        store.put.assert_awaited_once_with(
            CHAT_AGENT_ID,
            "Year {{ current_year }}",
            based_on_sha256=_SHIPPED_SHA256,
            expected_revision=0,
            updated_by="admin",
        )
        assert (saved.revision, saved.shipped_template_changed) == (7, False)

    @pytest.mark.parametrize(
        "template",
        [
            "{{ curent_date }}",
            "{% if %}",
            "{{ ''.__class__.__mro__ }}",
            "{% if false %}never{% endif %}  ",
        ],
        ids=["misspelled-variable", "syntax-error", "sandbox-escape", "blank"],
    )
    async def test_a_template_that_cannot_render_is_refused(
        self, service, store, template
    ):
        """A typo must fail the save, not silently render empty in every chat;
        and the sandbox refuses reaching Python internals."""
        with pytest.raises(InvalidPromptTemplateError):
            await service.update(
                SystemPromptUpdate(expected_revision=0, template=template), actor="a"
            )
        store.put.assert_not_awaited()

    async def test_an_oversized_template_is_refused(self, service, store):
        with pytest.raises(ContentTooLargeError):
            await service.update(
                SystemPromptUpdate(expected_revision=0, template="x" * 501), actor="a"
            )
        store.put.assert_not_awaited()


async def test_reset_drops_the_override_at_its_revision(service, store):
    prompt = await service.reset(SystemPromptReset(expected_revision=4))
    store.delete.assert_awaited_once_with(CHAT_AGENT_ID, expected_revision=4)
    assert prompt.revision == 0


def test_the_shipped_template_is_a_valid_override_starting_point():
    """An admin edits from the shipped text, so it must render as an override
    exactly as it renders shipped."""
    assert (
        render_prompt_override(shipped_chat_prompt_template())
        == render_chat_system_prompt()
    )

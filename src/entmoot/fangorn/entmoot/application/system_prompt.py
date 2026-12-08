"""Built-in agent base prompt management.

The chat agent's base prompt ships as a template; a platform admin may override
it. An override renders in a sandboxed Jinja environment with strict undefined
variables, so it can neither reach Python internals nor silently drop a
misspelled variable. It is rendered on write, so a template that cannot render
is refused, and again for every execution, so one that stops rendering (a
branch on the date, a variable a release removed) fails loudly instead of
running the agent with no base prompt.

An override records the shipped template it was saved against, so the admin is
told when a release changes the shipped prompt underneath it.
"""

from __future__ import annotations

import hashlib

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from fangorn.entmoot.application.builtin_agents import build_builtin_agent
from fangorn.entmoot.application.executors.chat.prompts_util import (
    chat_prompt_variables,
    shipped_chat_prompt_template,
)
from fangorn.entmoot.domain.content_limits import check_size
from fangorn.entmoot.domain.interfaces.system_prompt_store import ISystemPromptStore
from fangorn.entmoot.domain.models.agent import (
    AgentDefinition,
    BasePromptState,
    ExecutionMode,
)
from fangorn.entmoot.domain.models.system_prompt import (
    SystemPrompt,
    SystemPromptOverride,
    SystemPromptReset,
    SystemPromptUpdate,
)
from fangorn.heartwood.logging import logger

CHAT_AGENT_ID = ExecutionMode.CHAT.value

_ENVIRONMENT = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)


class InvalidPromptTemplateError(ValueError):
    """A base prompt override fails to parse or render, or renders blank."""


def render_prompt_override(template: str) -> str:
    """Render an admin override with the chat prompt variables.

    Raises:
        InvalidPromptTemplateError: If it fails to parse or render, or renders
            blank and would leave the agent with no base prompt.
    """
    try:
        rendered = _ENVIRONMENT.from_string(template).render(**chat_prompt_variables())
    except TemplateError as e:
        raise InvalidPromptTemplateError(str(e)) from e
    if not rendered.strip():
        raise InvalidPromptTemplateError("The template renders blank")
    return rendered


def _shipped_sha256() -> str:
    return hashlib.sha256(shipped_chat_prompt_template().encode()).hexdigest()


def _to_prompt(override: SystemPromptOverride) -> SystemPrompt:
    return SystemPrompt(
        agent_id=override.agent_id,
        template=override.template,
        is_modified=True,
        shipped_template=shipped_chat_prompt_template(),
        shipped_template_changed=override.based_on_sha256 != _shipped_sha256(),
        revision=override.revision,
        updated_by=override.updated_by,
        updated_at=override.updated_at,
    )


class SystemPromptService:
    """Reads, overrides and resets the chat agent's base prompt."""

    def __init__(self, store: ISystemPromptStore, *, max_chars: int) -> None:
        """Initialize the service.

        Args:
            store: Override persistence.
            max_chars: Cap on an override template.
        """
        self._store = store
        self._max_chars = max_chars

    async def get(self) -> SystemPrompt:
        """The effective template: the override, else the shipped one."""
        override = await self._store.get(CHAT_AGENT_ID)
        if override is not None:
            return _to_prompt(override)
        shipped = shipped_chat_prompt_template()
        return SystemPrompt(
            agent_id=CHAT_AGENT_ID,
            template=shipped,
            shipped_template=shipped,
            is_modified=False,
            revision=0,
        )

    async def render(self) -> str | None:
        """The rendered override for a new execution; ``None`` with no override.

        Raises:
            InvalidPromptTemplateError: If the stored override no longer renders,
                or renders blank.
        """
        override = await self._store.get(CHAT_AGENT_ID)
        return render_prompt_override(override.template) if override else None

    async def builtin_agent(self, agent_id: str) -> AgentDefinition:
        """A builtin agent as it runs: the chat agent carries the base prompt
        in force. For submission only; it holds the override's text.

        Raises:
            InvalidPromptTemplateError: If a stored override no longer renders.
        """
        prompt = await self.render() if agent_id == CHAT_AGENT_ID else None
        return build_builtin_agent(agent_id, system_prompt=prompt)

    async def listed_builtin_agent(self, agent_id: str) -> AgentDefinition:
        """A builtin agent as any workspace user may see it.

        The override is admin content, so the listing carries the shipped prompt
        and says whether an override replaces it. A broken override is reported
        as ``INVALID`` rather than failing the listing; submitting a chat still
        fails loudly.
        """
        agent = build_builtin_agent(agent_id)
        if agent_id != CHAT_AGENT_ID:
            return agent
        return agent.model_copy(update={"base_prompt_state": await self._state()})

    async def _state(self) -> BasePromptState:
        override = await self._store.get(CHAT_AGENT_ID)
        if override is None:
            return BasePromptState.SHIPPED
        try:
            render_prompt_override(override.template)
        except InvalidPromptTemplateError as e:
            logger.warning("The base prompt override does not render", error=str(e))
            return BasePromptState.INVALID
        return BasePromptState.OVERRIDDEN

    async def update(
        self, request: SystemPromptUpdate, *, actor: str | None
    ) -> SystemPrompt:
        """Store an override against the shipped template in force.

        Raises:
            ContentTooLargeError: If the template exceeds the size limit.
            InvalidPromptTemplateError: If the template cannot render, or renders
                blank.
            RevisionConflictError: If ``request.expected_revision`` is stale.
        """
        check_size("System prompt", request.template, self._max_chars)
        render_prompt_override(request.template)
        override = await self._store.put(
            CHAT_AGENT_ID,
            request.template,
            based_on_sha256=_shipped_sha256(),
            expected_revision=request.expected_revision,
            updated_by=actor,
        )
        return _to_prompt(override)

    async def reset(self, request: SystemPromptReset) -> SystemPrompt:
        """Drop the override and return the shipped prompt.

        Raises:
            RevisionConflictError: If ``request.expected_revision`` is stale.
        """
        await self._store.delete(
            CHAT_AGENT_ID, expected_revision=request.expected_revision
        )
        return await self.get()


__all__ = [
    "CHAT_AGENT_ID",
    "InvalidPromptTemplateError",
    "SystemPromptService",
    "render_prompt_override",
]

"""Render platform-managed context blocks into a chat system prompt.

Blocks are platform-managed and arrive already in prompt order. They are
appended to the base prompt — the built-in one or a custom agent's — and to
every spawned worker's, so an instruction the platform sets reaches every agent
that answers in the workspace.
"""

from __future__ import annotations

from collections.abc import Sequence

from fangorn.entmoot.domain.models.context_block import ContextBlockContent

_PREAMBLE = (
    "Standing instructions from the platform administrators. They apply to "
    "every request in this workspace."
)


def with_platform_context(prompt: str, blocks: Sequence[ContextBlockContent]) -> str:
    """Append ``blocks`` to ``prompt`` as one ``<platform_context>`` section.

    Args:
        prompt: The system prompt to extend.
        blocks: Enabled context blocks, in prompt order.

    Returns:
        ``prompt`` unchanged when there are no blocks, else the extended prompt.
    """
    if not blocks:
        return prompt
    sections = "\n\n".join(
        f"## {block.title}\n{block.body.strip()}" for block in blocks
    )
    return (
        f"{prompt}\n\n<platform_context>\n{_PREAMBLE}\n\n{sections}\n"
        "</platform_context>"
    )

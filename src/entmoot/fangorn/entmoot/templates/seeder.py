"""System agent template seeder.

Seeds system agent templates into the agent store on startup. System templates
are marked with ``is_system_template=True`` in metadata and cannot be deleted by
users.

Currently seeds only **Treebeard** (the platform guide / discovery assistant).
The former geospatial seed agents were retired — the chat executor is the single
analysis path now — and the deprecated-template cleanup below removes any stale
system template (e.g. an old ``geo-simple``) still present in a DB.
"""

from typing import Any

from fangorn.entmoot.domain.interfaces.agent_store import IAgentStore
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.templates.treebeard import get_treebeard_template
from fangorn.heartwood.logging import logger


def get_system_templates() -> list[AgentDefinition]:
    """Get all system agent templates.

    Returns:
        List of system AgentDefinition templates.
    """
    # Treebeard — platform guide and discovery assistant. The only seeded
    # system agent; everything else goes through the chat executor. Templates
    # carry no model and route through the platform LLM policy at execution.
    return [get_treebeard_template()]


async def seed_system_templates(
    store: IAgentStore,
) -> int:
    """Seed system agent templates into the store.

    Creates system templates if they don't exist. If a template already exists,
    it will be updated to match the current definition (preserving version history).

    Handles soft-deleted templates by restoring them with updated fields.
    Only cleans up deprecated templates when all expected templates seed
    successfully (to prevent accidental deletion during partial failures).

    Args:
        store: Agent store to seed templates into

    Returns:
        Number of templates seeded or updated
    """
    templates = get_system_templates()
    active_template_ids = {t.id for t in templates}
    seeded_count = 0
    seed_failures = 0

    for template in templates:
        try:
            existing = await store.get(template.id)

            if existing is None:
                # Check for soft-deleted agent with same ID (PK still exists)
                deleted = await store.get_including_deleted(template.id)
                if deleted is not None:
                    await store.restore(
                        template.id,
                        _template_fields(template),
                    )
                    logger.info(f"Restored soft-deleted system template: {template.id}")
                    seeded_count += 1
                else:
                    await store.save(template)
                    logger.info(f"Seeded system template: {template.id}")
                    seeded_count += 1
            else:
                needs_update = _needs_update(existing, template)

                if needs_update:
                    await store.update(
                        template.id,
                        _template_fields(template),
                    )
                    logger.info(f"Updated system template: {template.id}")
                    seeded_count += 1
                else:
                    logger.debug(f"System template already up-to-date: {template.id}")

        except Exception as e:
            logger.error(f"Failed to seed template {template.id}: {e}")
            seed_failures += 1

    # Guard cleanup against both seeding errors AND incomplete template generation.
    # During hot-reload, get_system_templates() may return a partial list. If we
    # see fewer generated templates than existing system templates in the DB,
    # assume the list is incomplete and skip cleanup.
    if seed_failures > 0:
        logger.warning(
            f"Skipping deprecated template cleanup due to {seed_failures} "
            f"seed failure(s) — cleanup requires all templates to seed successfully"
        )
    else:
        existing_system_count = await _count_existing_system_templates(store)
        if len(templates) < existing_system_count:
            logger.warning(
                f"Skipping deprecated template cleanup: generated {len(templates)} "
                f"templates but {existing_system_count} system templates exist in DB "
                f"— likely incomplete template generation (hot-reload?)"
            )
        else:
            await _cleanup_deprecated_templates(store, active_template_ids)

    return seeded_count


def _template_fields(template: AgentDefinition) -> dict[str, Any]:
    """Fields a seed writes onto an existing (or restored) template row."""
    return {
        "name": template.name,
        "description": template.description,
        "system_prompt": template.system_prompt,
        "tool_groups": template.tool_groups,
        "execution_mode": template.execution_mode,
        "model_id": template.model_id,
        "max_iterations": template.max_iterations,
        "metadata": template.metadata,
    }


def _needs_update(existing: AgentDefinition, template: AgentDefinition) -> bool:
    """Whether the stored row differs from the template in any field we write.

    Derived from ``_template_fields`` so the comparison cannot drift from the
    update payload.
    """
    return any(
        getattr(existing, key) != value
        for key, value in _template_fields(template).items()
    )


async def _count_existing_system_templates(store: IAgentStore) -> int:
    """Count active system templates in the store."""
    try:
        all_agents = await store.list_agents()
        return sum(1 for a in all_agents if a.metadata.get("is_system_template", False))
    except Exception:
        return 0


async def _cleanup_deprecated_templates(
    store: IAgentStore,
    active_template_ids: set[str],
) -> None:
    """Remove system templates that are no longer in the active list.

    Args:
        store: Agent store
        active_template_ids: Set of template IDs that should remain active
    """
    try:
        all_agents = await store.list_agents()
        for agent in all_agents:
            is_system = agent.metadata.get("is_system_template", False)
            if is_system and agent.id not in active_template_ids:
                await store.delete(agent.id)
                logger.info(f"Removed deprecated system template: {agent.id}")
    except Exception as e:
        logger.warning(f"Failed to cleanup deprecated templates: {e}")


__all__ = [
    "seed_system_templates",
    "get_system_templates",
]

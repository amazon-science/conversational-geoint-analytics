"""How the stored built-in skills converge on the set Entmoot ships.

Pure policy, so every case is testable without a database; the store applies
the plan inside one locked transaction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from fangorn.entmoot.domain.models.skill import (
    BuiltinSyncReport,
    SkillContent,
    SkillDefinition,
)


class StoredSkillVersions(BaseModel):
    """A stored skill's live content and, for a built-in, its seeded content."""

    model_config = ConfigDict(frozen=True)

    live: SkillContent
    seeded: SkillContent | None


class BuiltinSyncPlan(BaseModel):
    """The writes that converge the stored skills on the shipped built-ins."""

    insert: list[SkillDefinition] = Field(default_factory=list)
    refresh: list[SkillDefinition] = Field(
        default_factory=list,
        description="Unedited built-ins whose shipped content changed: take it.",
    )
    rebase: list[SkillDefinition] = Field(
        default_factory=list,
        description="Admin-edited built-ins whose shipped content changed: keep "
        "the edit and record the new seeded version for reset.",
    )
    orphan: list[str] = Field(
        default_factory=list,
        description="Edited built-ins no longer shipped: keep them as custom.",
    )
    prune: list[str] = Field(
        default_factory=list,
        description="Unedited built-ins no longer shipped: delete them.",
    )
    shadowed: list[str] = Field(
        default_factory=list,
        description="Shipped names a custom skill already holds: custom wins.",
    )

    def report(self) -> BuiltinSyncReport:
        """What the plan changes, by skill name."""
        return BuiltinSyncReport(
            inserted=[definition.name for definition in self.insert],
            refreshed=[definition.name for definition in self.refresh],
            rebased=[definition.name for definition in self.rebase],
            pruned=list(self.prune),
            orphaned=list(self.orphan),
            shadowed=list(self.shadowed),
        )


def plan_builtin_sync(
    stored: Mapping[str, StoredSkillVersions],
    shipped: Sequence[SkillDefinition],
) -> BuiltinSyncPlan:
    """Plan the writes that make the stored built-ins match ``shipped``.

    Args:
        stored: Every stored skill by name, custom and built-in.
        shipped: The built-in definitions this Entmoot ships.

    Returns:
        The plan; empty when the stored built-ins already match.
    """
    plan = BuiltinSyncPlan()
    for definition in shipped:
        current = stored.get(definition.name)
        content = definition.content()
        if current is None:
            plan.insert.append(definition)
        elif current.seeded is None:
            plan.shadowed.append(definition.name)
        elif current.seeded == content:
            continue
        elif current.live == current.seeded:
            plan.refresh.append(definition)
        else:
            plan.rebase.append(definition)
    shipped_names = {definition.name for definition in shipped}
    for name, current in stored.items():
        if current.seeded is None or name in shipped_names:
            continue
        if current.live == current.seeded:
            plan.prune.append(name)
        else:
            plan.orphan.append(name)
    return plan


__all__ = ["BuiltinSyncPlan", "StoredSkillVersions", "plan_builtin_sync"]

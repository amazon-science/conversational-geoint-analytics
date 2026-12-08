"""plan_builtin_sync: how stored built-ins converge on the shipped set.

Every branch of the policy, without a database; tests/db pins that the store
applies a plan atomically.
"""

from __future__ import annotations

from fangorn.entmoot.domain.models.skill import SkillContent, SkillDefinition
from fangorn.entmoot.domain.skill_sync import (
    BuiltinSyncPlan,
    StoredSkillVersions,
    plan_builtin_sync,
)


def _content(text: str) -> SkillContent:
    return SkillContent(description=text, instructions=text, sdk_scopes=["spatial"])


def _shipped(name: str, text: str) -> SkillDefinition:
    return SkillDefinition(name=name, **_content(text).model_dump())


def _builtin(seeded: str, live: str | None = None) -> StoredSkillVersions:
    return StoredSkillVersions(live=_content(live or seeded), seeded=_content(seeded))


def _custom(text: str) -> StoredSkillVersions:
    return StoredSkillVersions(live=_content(text), seeded=None)


def test_a_new_builtin_is_inserted():
    plan = plan_builtin_sync({}, [_shipped("a", "v1")])
    assert [d.name for d in plan.insert] == ["a"]
    assert plan.report().inserted == ["a"]


def test_an_unchanged_builtin_is_left_alone():
    plan = plan_builtin_sync({"a": _builtin("v1")}, [_shipped("a", "v1")])
    assert plan == BuiltinSyncPlan()


def test_an_unedited_builtin_takes_the_new_shipped_content():
    plan = plan_builtin_sync({"a": _builtin("v1")}, [_shipped("a", "v2")])
    assert [d.name for d in plan.refresh] == ["a"]
    assert plan.rebase == []


def test_an_edited_builtin_keeps_the_edit_and_rebases_its_reset_target():
    plan = plan_builtin_sync({"a": _builtin("v1", live="admin")}, [_shipped("a", "v2")])
    assert [d.name for d in plan.rebase] == ["a"]
    assert plan.refresh == []
    assert plan.report().rebased == ["a"]


def test_a_custom_skill_holding_a_shipped_name_wins():
    plan = plan_builtin_sync({"a": _custom("mine")}, [_shipped("a", "v1")])
    assert plan.shadowed == ["a"]
    assert plan.insert == plan.refresh == plan.rebase == []


def test_an_unedited_builtin_no_longer_shipped_is_pruned():
    plan = plan_builtin_sync({"gone": _builtin("v1")}, [])
    assert (plan.prune, plan.orphan) == (["gone"], [])


def test_an_edited_builtin_no_longer_shipped_is_kept_as_custom():
    plan = plan_builtin_sync({"gone": _builtin("v1", live="admin")}, [])
    assert (plan.prune, plan.orphan) == ([], ["gone"])


def test_custom_skills_are_never_pruned():
    plan = plan_builtin_sync({"mine": _custom("x")}, [])
    assert plan.prune == plan.orphan == []

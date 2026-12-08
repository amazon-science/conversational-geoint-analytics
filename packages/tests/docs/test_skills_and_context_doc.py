"""The skills-and-context docs state facts the code owns; keep them equal.

The limits table hand-copies ``EntmootConfig`` defaults, and the built-in
skills are named in the concept page and in Entmoot's agent guide. A changed
default or an added, renamed or retired built-in fails here instead of leaving
a stale page behind.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fangorn.entmoot.application.skills import BUILTIN_SKILLS_DIR
from fangorn.entmoot.config import EntmootConfig

REPO_ROOT = Path(__file__).resolve().parents[3]
CONCEPT_DOC = REPO_ROOT / "docs/concepts/skills-and-context.md"
ENTMOOT_GUIDE = REPO_ROOT / "src/entmoot/AGENTS.md"

_SHIPPED = sorted(path.parent.name for path in BUILTIN_SKILLS_DIR.glob("*/SKILL.md"))
_LIMITS = [
    "skill_description_max_chars",
    "skill_instructions_max_chars",
    "context_max_chars",
    "system_prompt_max_chars",
    "workspace_skills_max",
]


@pytest.mark.parametrize("field", _LIMITS)
def test_the_limits_table_matches_the_config_defaults(field: str) -> None:
    env_var = f"ENTMOOT_{field.upper()}"
    match = re.search(rf"`{env_var}`\s*\|\s*`?([\d.]+)`?\s*\|", CONCEPT_DOC.read_text())
    assert match, f"{env_var} has no row in {CONCEPT_DOC.name}"
    assert float(match.group(1)) == EntmootConfig.model_fields[field].default


def test_the_concept_page_names_exactly_the_shipped_builtins() -> None:
    match = re.search(
        r"`src/entmoot/fangorn/entmoot/skills/<name>/SKILL\.md`:\s*(.*?)\.\s",
        CONCEPT_DOC.read_text(),
        re.S,
    )
    assert match, f"no built-in list in {CONCEPT_DOC.name}"
    assert sorted(re.findall(r"`([a-z0-9-]+)`", match.group(1))) == _SHIPPED


def test_the_entmoot_guide_tables_exactly_the_shipped_builtins() -> None:
    rows = re.findall(r"^\| `([a-z0-9-]+)` \| `", ENTMOOT_GUIDE.read_text(), re.M)
    assert sorted(rows) == _SHIPPED


def test_the_concept_page_states_the_always_on_scope_exception() -> None:
    """A skill's scopes are normally withheld from the always-on catalogue and
    appended to its playbook; ``_ALWAYS_ON_SCOPES`` are the exception. The page
    must say so for every such scope, as the Entmoot guide does, or it describes
    the rule as having none."""
    from fangorn.entmoot.application.executors.chat.skills_util import _ALWAYS_ON_SCOPES

    for doc in (CONCEPT_DOC, ENTMOOT_GUIDE):
        text = " ".join(doc.read_text().split())
        assert "One exception" in text, f"{doc.name} states no exception"
        for scope in sorted(_ALWAYS_ON_SCOPES):
            assert f"`{scope}`" in text[text.index("One exception") :], (
                f"{doc.name} does not name the always-on scope {scope!r}"
            )

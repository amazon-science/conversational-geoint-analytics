"""The built-in SKILL.md documents Entmoot ships must be accepted at startup.

Entmoot seeds every ``entmoot/skills/*/SKILL.md`` when it starts and refuses to
start if any document is malformed, over a limit, or names an unknown SDK
scope. These pin that the shipped set would be accepted, so a bad edit fails
here rather than as a rollout that never becomes ready.
"""

from __future__ import annotations

import pytest

from fangorn.entmoot.application.skills import (
    BUILTIN_SKILLS_DIR,
    parse_skill_document,
    shipped_skill_documents,
)
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import ALL_SCOPES

DOCUMENTS = sorted(BUILTIN_SKILLS_DIR.glob("*/SKILL.md"))


def test_the_shipped_set_is_not_empty():
    assert DOCUMENTS, f"no SKILL.md under {BUILTIN_SKILLS_DIR}"
    assert len(shipped_skill_documents()) == len(DOCUMENTS)


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda p: p.parent.name)
def test_each_document_parses_under_its_directory_name(path):
    assert parse_skill_document(path.read_text()).name == path.parent.name


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda p: p.parent.name)
def test_each_document_names_only_real_sdk_scopes(path):
    assert set(parse_skill_document(path.read_text()).sdk_scopes) <= ALL_SCOPES


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda p: p.parent.name)
def test_each_document_fits_the_default_limits(path):
    skill = parse_skill_document(path.read_text())
    defaults = EntmootConfig.model_fields
    assert len(skill.description) <= defaults["skill_description_max_chars"].default
    assert len(skill.instructions) <= defaults["skill_instructions_max_chars"].default


def test_the_runtime_wiring_survived_the_move_out_of_code():
    """The per-skill wiring that used to be Python tables reads back intact."""
    seeded = {
        skill.name: skill
        for skill in (parse_skill_document(p.read_text()) for p in DOCUMENTS)
    }
    assert seeded["spatial-analytics"].sdk_scopes == ["spatial"]
    assert seeded["script-authoring"].sdk_scopes == ["scripts"]
    assert seeded["artifact-authoring"].sdk_scopes == ["artifacts"]
    assert seeded["automl"].sdk_scopes == ["builds"]
    assert seeded["model-building"].sdk_scopes == ["automl"]
    assert seeded["document-qa"].sdk_scopes == ["documents"]
    assert [name for name, s in seeded.items() if s.lead_only] == [
        "automl",
        "document-qa",
    ]

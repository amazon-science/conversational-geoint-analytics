"""The model-building skill's science catalogue is the library's own catalogue.

The agent sandbox cannot import ``fangorn.roots.geospatial.science``, so the model-builder learns
what it can write against in ``training_code`` and ``predictor_code`` from a list
in its skill. A function added, renamed or removed in the library fails here
instead of leaving the agent a stale list.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

import fangorn.roots.geospatial.science

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILL = REPO_ROOT / "src/entmoot/fangorn/entmoot/skills/model-building/SKILL.md"
_HEADING = "## Reference: the `fangorn.roots.geospatial.science` catalogue"


def _skill_catalogue() -> dict[str, list[str]]:
    section = SKILL.read_text().split(_HEADING, 1)[1].split("\n## ", 1)[0]
    return {
        match.group(1): re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", match.group(2))
        for match in re.finditer(r"^- \*\*(\w+)\*\*: (.+)$", section, re.MULTILINE)
    }


class TestTheSkillCatalogue:
    def test_it_lists_exactly_the_library_catalogue(self) -> None:
        library = {
            subject: sorted(names)
            for subject, names in fangorn.roots.geospatial.science.catalog().items()
        }
        listed = {
            subject: sorted(names) for subject, names in _skill_catalogue().items()
        }
        assert listed == library

    @pytest.mark.parametrize(
        ("subject", "name"),
        [
            (subject, name)
            for subject, names in fangorn.roots.geospatial.science.catalog().items()
            for name in names
        ],
    )
    def test_every_name_imports_from_its_subject(self, subject: str, name: str) -> None:
        module = importlib.import_module(f"fangorn.roots.geospatial.science.{subject}")
        assert hasattr(module, name)

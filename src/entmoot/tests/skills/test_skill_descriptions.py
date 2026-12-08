"""A skill's description must advertise the capabilities its body documents.

Skills load on demand: only the front-matter ``description`` is in the model's
context until it calls the ``skills`` tool. So the description is the *only*
activation signal, and a capability missing from it is unreachable — the agent
cannot know to look.

This failed in production (#758). The ``spatial-analytics`` description listed
density, hotspots, corridors, dwell, cycles and anomaly scoring, but never
mentioned prediction or forecasting, while the body documented
``build_transition_table`` and ``predict_trajectory`` in detail. Asked to
"predict where the tanker is likely to be 12 hours from now", the agent hand-
rolled dead reckoning instead. Once prompted it found the skill immediately and
said: "This is exactly the kind of situation where I should activate the
spatial-analytics skill first." It was never reluctant; the trigger simply did
not cover forecasting.

These tests are deliberately about *vocabulary coverage* rather than exact
wording, so a description can be rewritten freely as long as it still advertises
what the body can do.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from fangorn.entmoot.application.skills import BUILTIN_SKILLS_DIR

_SKILLS_DIR = BUILTIN_SKILLS_DIR


def _front_matter_description(path: pathlib.Path) -> str:
    """Return the YAML ``description`` block of a SKILL.md, lowercased."""
    text = path.read_text()
    m = re.search(r"^---\s*$(.*?)^---\s*$", text, re.M | re.S)
    assert m, f"{path} has no front matter"
    fm = m.group(1)
    d = re.search(r"^description:\s*>-?\s*$(.*?)(?=^\w+:)", fm, re.M | re.S)
    if not d:
        d = re.search(r"^description:\s*(.+)$", fm, re.M)
        return d.group(1).lower() if d else ""
    return d.group(1).lower()


def _body(path: pathlib.Path) -> str:
    """Return the body of a SKILL.md, lowercased, without its reference sections.

    A ``## Reference:`` section lists a library's names for code the agent ships
    elsewhere (the model-building skill's science catalogue). Naming
    ``find_hotspots`` there does not make the skill a density-estimation skill,
    so reference sections are not read for capability markers.
    """
    text = path.read_text()
    m = re.search(r"^---\s*$.*?^---\s*$(.*)", text, re.M | re.S)
    body = m.group(1) if m else text
    body = re.sub(r"^## Reference:.*?(?=^## |\Z)", "", body, flags=re.M | re.S)
    return body.lower()


def _skill_paths() -> list[pathlib.Path]:
    return sorted(_SKILLS_DIR.glob("*/SKILL.md"))


def test_skills_are_discoverable():
    paths = _skill_paths()
    assert paths, f"no SKILL.md found under {_SKILLS_DIR}"


@pytest.mark.parametrize("path", _skill_paths(), ids=lambda p: p.parent.name)
def test_every_skill_has_a_non_trivial_description(path):
    desc = _front_matter_description(path)
    assert len(desc.split()) >= 15, (
        f"{path.parent.name}'s description is too thin to match a user's phrasing "
        f"against: {desc!r}"
    )


# Capability -> the words a user would plausibly use for it. A skill whose body
# documents the capability must advertise at least one of them.
_CAPABILITY_VOCABULARY = {
    "trajectory prediction": (
        "predict",
        "prediction",
        "forecast",
        "trajectory",
        "where it will be",
        "forward",
    ),
    "route deviation": ("deviat", "unexpected", "anomal", "departed"),
    "density estimation": ("density", "concentrat", "hotspot"),
    "cycle detection": ("cycle", "schedule", "periodic", "rhythm"),
    "dwell analysis": ("dwell", "how long", "stay"),
}

# Body markers that indicate a skill genuinely fronts the capability.
_CAPABILITY_BODY_MARKERS = {
    "trajectory prediction": ("predict_trajectory", "build_transition_table"),
    "route deviation": ("detect_route_deviations",),
    "density estimation": ("build_kde", "find_hotspots"),
    "cycle detection": ("detect_cycles", "periodicity"),
    "dwell analysis": ("analyze_dwell",),
}


@pytest.mark.parametrize("path", _skill_paths(), ids=lambda p: p.parent.name)
def test_description_advertises_every_capability_the_body_documents(path):
    """The activation trigger must cover what the skill can actually do.

    Progressive disclosure means an unadvertised capability is invisible. This is
    the check that would have caught #758 before a user did.
    """
    desc = _front_matter_description(path)
    body = _body(path)

    missing = []
    for capability, markers in _CAPABILITY_BODY_MARKERS.items():
        fronts_it = any(mk in body for mk in markers)
        if not fronts_it:
            continue
        vocab = _CAPABILITY_VOCABULARY[capability]
        if not any(word in desc for word in vocab):
            missing.append((capability, vocab))

    assert not missing, (
        f"{path.parent.name}'s body documents capabilities its description never "
        f"advertises, so the agent cannot know to activate it for them: "
        + "; ".join(f"{cap} (expected one of {v})" for cap, v in missing)
    )


def test_spatial_analytics_advertises_prediction_specifically():
    """Pins the #758 regression directly.

    The generic check above would pass if any prediction word appeared anywhere.
    This asserts the forward-looking framing a user actually asks in, since that
    is the phrasing that failed to match.
    """
    path = _SKILLS_DIR / "spatial-analytics" / "SKILL.md"
    desc = _front_matter_description(path)

    for word in ("predict", "forecast", "trajectory"):
        assert word in desc, (
            f"'{word}' missing from the spatial-analytics activation description; "
            f"a user asking to predict a future position would not match it"
        )

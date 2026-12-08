"""The model-building skill's notebook library table must match the real sandbox.

The skill tells the agent which libraries each of its three environments has. The
notebook's set is not a matter of documentation — it is
``SandboxConfig.for_data_science().allowed_modules``, enforced by the interpreter's
import guard. A skill that names a library the guard refuses sends the agent at an
``ImportError`` with no steering hint, mid-build.

This shipped: the skill claimed the notebook had scipy, xgboost, mlflow and PIL
(it has none of them) while a whole section told the agent to compute a covariance
"in your notebook with numpy/scipy". Nothing caught it, because the claim lives in
markdown and the truth lives in a pydantic default.
"""

from __future__ import annotations

import re

from fangorn.entmoot.application.skills import BUILTIN_SKILLS_DIR
from fangorn.entmoot.domain.models.sandbox import SandboxConfig

_SKILL = BUILTIN_SKILLS_DIR / "model-building" / "SKILL.md"

# The table row describing the notebook. Its "does NOT have" cell is the claim
# under test; the row is found by its leading label rather than by line number.
_NOTEBOOK_ROW = re.compile(r"^\|\s*\*\*Your notebook\*\*.*$", re.M)


def _notebook_row() -> str:
    text = _SKILL.read_text()
    match = _NOTEBOOK_ROW.search(text)
    assert match, (
        "the model-building skill no longer has a '**Your notebook**' table row — update "
        "this test to find the notebook's library claim wherever it now lives"
    )
    return match.group(0)


def _allowed_notebook_modules() -> set[str]:
    return {m.name for m in SandboxConfig.for_data_science().allowed_modules}


def _notebook_aliases() -> dict[str, str]:
    """The short names the sandbox binds, read off the preset that binds them.

    The skill names a library by the alias the agent types, so a hand-written map
    here would go stale the moment a preset grants another aliased module.
    """
    return {
        m.alias: m.name
        for m in SandboxConfig.for_data_science().allowed_modules
        if m.alias
    }


def test_skill_does_not_promise_a_library_the_import_guard_refuses():
    """Every library the skill names as absent must genuinely be absent, and
    every one it names as present must be in the allowlist."""
    row = _notebook_row()
    _, has_cell, missing_cell = (c.strip() for c in row.strip("|").split("|"))
    allowed = _allowed_notebook_modules()

    aliases = _notebook_aliases()
    named_present = {
        aliases.get(name, name) for name in re.findall(r"`([\w.]+)`", has_cell)
    }
    absent_but_claimed = sorted(named_present - allowed)
    assert not absent_but_claimed, (
        f"the skill tells the agent its notebook has {absent_but_claimed}, but "
        f"SandboxConfig.for_data_science() does not allow them — the import guard "
        f"will refuse the import. Allowed: {sorted(allowed)}"
    )

    named_absent = set(re.findall(r"`([\w.]+)`", missing_cell))
    present_but_denied = sorted(named_absent & allowed)
    assert not present_but_denied, (
        f"the skill tells the agent its notebook lacks {present_but_denied}, but "
        f"the sandbox does allow them — the agent will avoid a library it has"
    )


def test_the_notebook_cannot_import_os():
    """The skill states this as a hard rule in two places, and the training-script
    guidance depends on it (``import os`` belongs only in the Job's code string)."""
    assert "os" not in _allowed_notebook_modules()


def test_the_silent_failure_requirements_reach_the_model_builder():
    """The model-builder has no ``ml`` namespace, so it cannot read ``help(ml.train)``.

    Two training-script requirements fail silently — the Job succeeds, then every
    invocation of the capability fails — so the playbook has to state them
    itself, along with the inputs the training pod provides.
    """
    playbook = _SKILL.read_text()
    for requirement in (
        "SERIALIZATION_FORMAT_CLOUDPICKLE",
        "infer_signature",
        "FANGORN_INPUT_TRAIN_LOCATION",
        "FANGORN_OUTPUT_HOLDOUT_LOCATION",
        "FANGORN_MODEL_NAME",
        "FANGORN_EXPERIMENT_NAME",
    ):
        assert requirement in playbook, (
            f"{requirement!r} is no longer in the model-building skill, and the "
            "model-builder has no other way to learn it"
        )

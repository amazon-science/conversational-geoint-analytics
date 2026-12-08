"""Promises the seeded built-in playbooks make, asserted on their text.

These guard the defaults Entmoot seeds at startup; an admin may later edit a
built-in, but a fresh platform must start from playbooks that hold these
properties. Runtime behaviour (the generated SDK reference, availability
filtering) is tested in ``frameworks/chat/test_skills.py``.
"""

from __future__ import annotations

import contextlib
import io
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from fangorn.entmoot.application.builds.runner import _BASELINE_PREFIX
from fangorn.entmoot.application.skills import (
    parse_skill_document,
    shipped_skill_documents,
)
from fangorn.entmoot.domain.models.build import _METRICS_BY_TASK
from fangorn.entmoot.domain.models.skill import SkillDefinition
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import CHAT_DENIED_TOOL_PATTERNS
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH

SYSTEM_PROMPT = (
    Path(__file__).resolve().parents[2]
    / "fangorn/entmoot/application/executors/chat/prompts/system.xml.j2"
)

SHIPPED = {
    skill.name: skill
    for skill in (
        parse_skill_document(document) for document in shipped_skill_documents()
    )
}


def _skill(name: str) -> SkillDefinition:
    return SHIPPED[name]


@pytest.mark.parametrize("name", sorted(SHIPPED))
def test_descriptions_say_activation_persists_across_turns(name):
    """A skill must not invite re-activation on every turn.

    The description is what the model reads in the system prompt when deciding
    whether to call ``skills``. Phrased as an unconditional "Activate whenever
    the user asks ...", the agent re-activated on EVERY turn of a multi-turn
    conversation — 5 of 5 multi-turn adversarial scenarios fetched the playbook
    twice, re-injecting ~20K characters that were already in context, because
    the persisted ``skills`` tool-return is replayed into later turns.
    """
    desc = _skill(name).description.lower()
    assert "once per conversation" in desc, (
        f"{name}'s description must scope activation to once per conversation, "
        "or the agent re-activates every turn"
    )
    assert "stay in context" in desc, (
        f"{name}'s description must say the instructions persist, so the agent "
        "knows a re-activation is redundant"
    )


def test_script_authoring_steers_edits_to_update_not_write():
    """The playbook must name ``scripts.update`` for an edit.

    Live drive: asked to save a script and then change it, the agent called
    ``scripts.write`` twice and left the workspace with two same-named rows. It
    was following the skill — ``scripts.update`` appeared NOWHERE in it. Since
    ``write`` always mints a new id, the second row also stranded the schedule
    on the first. Both the verb and the reason must be in the prose.
    """
    playbook = _skill("script-authoring").instructions.lower()
    assert "scripts.update" in playbook
    assert "new id" in playbook, (
        "the playbook must explain WHY write is wrong for an edit — that it "
        "mints a new id — not merely mention update in passing"
    )


class TestAutomlSkill:
    def test_description_gates_activation_as_a_last_resort(self):
        """Training provisions a K8s Job and a serving pod, so the trigger must
        push the agent to rule out the cheaper routes first — in the
        DESCRIPTION, the only part read before activation."""
        desc = _skill("automl").description.lower()
        assert "last resort" in desc
        for cheaper in ("dir(capabilities)", "sql", "spatial-analytics"):
            assert cheaper in desc, (
                f"the trigger must name {cheaper} as a route to rule out first"
            )

    def test_no_lead_route_imports_the_science_library(self):
        """The lead's sandbox cannot import the science library, so neither the
        trigger nor the playbook may offer it as a route the lead can take."""
        skill = _skill("automl")
        assert "fangorn.roots.geospatial.science" not in skill.description
        assert "fangorn.roots.geospatial.science" not in skill.instructions

    def test_playbook_delegates_the_build_instead_of_running_it(self):
        """The lead no longer trains: it briefs the model-builder and follows the
        build. A playbook that still walks it through ml.* sends it at verbs it
        is not meant to use."""
        playbook = _skill("automl").instructions
        assert "model-builder" in playbook
        assert "builds.status" in playbook
        for verb in ("ml.train", "ml.deploy", "ml.register_endpoint", "ml.job_status"):
            assert verb not in playbook

    def test_playbook_deletes_through_a_tool_chat_is_allowed_to_call(self):
        """The delete path is a tools.call to a model-authoring tool, which the
        chat deny list otherwise closes. If the list ever grows to cover it, the
        playbook would send the agent at a refusal, so the two are pinned."""
        playbook = _skill("automl").instructions
        tool = "roots-mlops-capabilities_DeleteCapability"

        assert re.search(rf'tools\.call\(\s*"{tool}"', playbook)
        assert not any(pattern in tool for pattern in CHAT_DENIED_TOOL_PATTERNS)

    def test_playbook_teaches_following_a_build_not_resubmitting_it(self):
        """A build outlives one status call. An agent that reads a build that is
        not done as a failure resubmits, and the conversation allows one build."""
        playbook = _skill("automl").instructions.lower()
        assert "build.done" in playbook
        assert "do not resubmit" in playbook

    def test_playbook_states_the_name_limit_a_build_enforces(self):
        """A name past the limit is refused at submit, so the lead must pick a
        shorter one before briefing the model-builder."""
        playbook = " ".join(_skill("automl").instructions.split())

        assert f"at most {MAX_CAPABILITY_NAME_LENGTH} characters" in playbook


def _training_template() -> str:
    """The first Python block of the model-building playbook's training section."""
    section = _skill("model-building").instructions.split(
        "## 3. Write the training code", 1
    )[1]
    return section.split("```python\n", 1)[1].split("```", 1)[0]


class TestModelBuildingSkill:
    def test_the_training_template_meets_the_platform_contract(
        self, tmp_path, monkeypatch
    ):
        """Run the template as copied, with only MLflow stubbed.

        Its contract is what the worker reads back and what serving needs. The
        metric and its random-guess baseline must be logged under the names the
        runner looks for, and the model must be registered with cloudpickle and
        a signature but no input_example, or the capability dies after training
        looks fine.
        """
        rng = np.random.default_rng(0)
        labels = rng.choice(["clear", "rain", "storm"], size=200)
        centre = {"clear": 0.0, "rain": 5.0, "storm": 10.0}
        readings = {
            name: [centre[label] + rng.normal(0, 0.5) for label in labels]
            for name in ("temperature", "humidity", "wind_speed", "pressure")
        }
        data = tmp_path / "train.parquet"
        pd.DataFrame({**readings, "weather": labels}).to_parquet(data)
        holdout = tmp_path / "holdout.parquet"
        monkeypatch.setenv("FANGORN_INPUT_TRAIN_LOCATION", str(data))
        monkeypatch.setenv("FANGORN_OUTPUT_HOLDOUT_LOCATION", str(holdout))
        monkeypatch.setenv("FANGORN_EXPERIMENT_NAME", "experiment")
        monkeypatch.setenv("FANGORN_MODEL_NAME", "ws__weather")

        mlflow = MagicMock()
        mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE = "cloudpickle"
        mlflow.start_run.return_value.__enter__.return_value.info.run_id = "run-1"
        modules = {
            "mlflow": mlflow,
            "mlflow.sklearn": mlflow.sklearn,
            "mlflow.models": MagicMock(),
        }
        printed = io.StringIO()
        with (
            patch.dict(sys.modules, modules),
            contextlib.redirect_stdout(printed),
        ):
            exec(compile(_training_template(), "<model-building>", "exec"), {})

        logged = {c.args[0]: c.args[1] for c in mlflow.log_metric.call_args_list}
        assert set(logged) == {"f1_macro", f"{_BASELINE_PREFIX}f1_macro"}
        assert all(isinstance(value, float) for value in logged.values())
        assert logged["f1_macro"] > logged[f"{_BASELINE_PREFIX}f1_macro"]
        mlflow.set_experiment.assert_called_once_with("experiment")
        registered = mlflow.sklearn.log_model.call_args.kwargs
        assert registered["registered_model_name"] == "ws__weather"
        assert registered["serialization_format"] == "cloudpickle"
        assert "signature" in registered
        assert "input_example" not in registered
        assert "run_id=run-1" in printed.getvalue()
        # The rows the score came from, as callers send them, with the label.
        held_out = pd.read_parquet(holdout)
        assert list(held_out.columns) == [*readings, "weather"]
        assert len(held_out) == 40

    def test_the_playbook_offers_every_metric_a_spec_accepts(self):
        """A metric the validator allows but the playbook never names is one the
        model-builder cannot be expected to choose."""
        playbook = _skill("model-building").instructions
        for metric in set().union(*_METRICS_BY_TASK.values()):
            assert f"`{metric}`" in playbook, f"{metric} is missing from the playbook"


_SOURCE_CALL = re.compile(r"data\.sources(?:\.\w+|\[[^\]]+\])\(([^()]*)\)")
_FETCH_KNOBS = {"where", "location", "layer", "title"}


@pytest.mark.parametrize(
    "name,text",
    [pytest.param(s.name, s.instructions, id=s.name) for s in SHIPPED.values()]
    + [pytest.param("system prompt", SYSTEM_PROMPT.read_text(), id="system-prompt")],
)
def test_source_fetch_examples_pass_only_the_common_knobs(name, text):
    """A source fetch raises on a keyword the source does not declare.

    No source declares a time window, so an example passing one teaches the
    agent a call that fails; a window is a ``where=`` on the source's column.
    """
    keywords = {
        kw
        for args in _SOURCE_CALL.findall(text)
        for kw in re.findall(r"(\w+)\s*=(?!=)", args)
    }

    assert keywords <= _FETCH_KNOBS, f"{name}: {sorted(keywords - _FETCH_KNOBS)}"

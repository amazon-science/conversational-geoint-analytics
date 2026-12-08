"""The SDK surface a deployment can tune, and the prompts that describe it.

Two requirements, each an operator- or agent-visible promise rather than a
coverage target:

1. A configuration that cannot hold one cached result is rejected at load, not
   silently unenforced at run time.
2. An agent told which libraries its notebook has is told the truth. The model-building
   skill enumerates that set by hand, so it is asserted against the sandbox
   preset that grants the notebook's and the dependency that puts the same
   libraries in the predictor image.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.application.skills import BUILTIN_SKILLS_DIR
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import describe_scoped_catalog

_SRC_DIR = Path(__file__).resolve().parents[3]

# The one agent-facing document that enumerates, by hand, what each of the three
# environments can import. Every other chat prompt points at the SDK instead.
MODEL_BUILDING_SKILL = BUILTIN_SKILLS_DIR / "model-building" / "SKILL.md"

# The predictor image installs fangorn.roots.geospatial.science from source, so what that package
# DECLARES is what the serving environment actually has. Read it rather than the
# image's own requirements.txt, which lists neither geometry library and gives
# the wrong answer read alone.
FANGORN_SCIENCE_PYPROJECT = (
    _SRC_DIR.parent / "packages/roots/geospatial/science/pyproject.toml"
)

# Geometry libraries the data-science preset grants. The tools hand back WKT, so
# an agent that does not know it has these hand-parses the strings instead.
GEOMETRY_MODULES = ("shapely", "geopandas")


class TestTheInvokerKnobsReachTheInvoker:
    """Requirement: an ``ENTMOOT_SDK_*`` setting changes real invoker behaviour.

    A config field that never reaches the code is worse than a constant — it
    reads as tunable and silently is not. These assert the value arrives, so the
    chain config -> SandboxFactory -> SDKToolInvoker cannot rot silently.
    """

    def test_the_factory_threads_every_knob_to_every_invoker(self):
        factory = SandboxFactory(
            gateway=MagicMock(),
            loop=MagicMock(),
            request_context=MagicMock(),
            max_identical_calls=3,
            tool_name_hint_max_matches=9,
            repeat_effect_notice_floor=7,
            max_replays_per_signature=4,
            replay_max_bytes=2048,
            replay_cache_max_bytes=8192,
        )

        invoker = factory._new_invoker()

        assert invoker._tool_name_hint_max_matches == 9
        assert invoker._repeat_effect_notice_at == 7
        assert invoker._max_replays_per_signature == 4
        # The two byte ceilings are pass-throughs too. "Every knob" claimed more
        # than the test constructed, which is how a knob that stops arriving goes
        # unnoticed — the defect this class exists to catch.
        assert invoker._replay_max_bytes == 2048
        assert invoker._replay_cache_bytes == 8192

    def test_every_declared_knob_has_an_attribute_to_forward(self):
        """Asserted over the mapping, so a new knob cannot be half-wired.

        The branch-per-knob version let the test's "every knob" claim drift from
        what the factory actually forwarded; keying on the declaration is what
        makes the two the same fact.
        """
        factory = SandboxFactory(
            gateway=MagicMock(), loop=MagicMock(), request_context=MagicMock()
        )

        for keyword, field in SandboxFactory.OVERRIDABLE_KNOBS.items():
            assert hasattr(factory, f"_{keyword}"), (
                f"{keyword} is declared overridable but the factory stores no "
                f"_{keyword} to forward"
            )
            assert keyword in inspect.signature(SDKToolInvoker).parameters, (
                f"{keyword} is forwarded to SDKToolInvoker, which takes no such "
                f"argument"
            )
            assert field in EntmootConfig.model_fields, (
                f"{keyword} is read from EntmootConfig.{field}, which does not exist"
            )

    def test_the_catalogue_budget_reaches_the_rendered_catalogue(self):
        """The one knob that is paid in the system prompt on every model call.

        It was a module constant, so an operator could not trade catalogue detail
        against context at all. Asserted on the rendered text rather than on an
        attribute: the budget only matters if it changes what ships.
        """
        scopes = frozenset({"geo", "workspace"})

        generous = describe_scoped_catalog(scopes, 4000)
        tight = describe_scoped_catalog(scopes, 120)

        assert len(tight) < len(generous), (
            "the per-verb budget did not reach the catalogue renderer, so the "
            "config field is inert"
        )

    def test_a_spawned_worker_renders_at_the_configured_budget(self):
        """A worker's prompt is paid in the same turn as the lead's.

        A budget that reaches `chat/executor.py` and nothing else moves the lead's
        prompt while every worker spawned inside the same turn renders at the
        frozen default — a setting that reads as tunable and silently is not.
        Asserted on the worker prompt rather than on the renderer, because passing
        the budget to the renderer directly is exactly what cannot see that gap.
        """
        from fangorn.entmoot.application.executors.chat import spawn as spawn_module
        from fangorn.entmoot.domain.models.spawn import ChatSpawnTask

        task = ChatSpawnTask(
            role="worker",
            goal="count things",
            scopes=["geo", "workspace"],
            system_prompt="You count things.",
        )

        generous = spawn_module._worker_system_prompt(
            task,
            agent_context=AgentContext(),
            skills_available=False,
            catalog_description_max_chars=4000,
        )
        tight = spawn_module._worker_system_prompt(
            task,
            agent_context=AgentContext(),
            skills_available=False,
            catalog_description_max_chars=120,
        )

        assert len(tight) < len(generous), (
            "a spawned worker's SDK reference ignored the configured budget, so "
            "the setting moves the lead's prompt only"
        )

    def test_its_default_is_the_config_fields_default(self):
        """One source for the number, so code and config cannot drift."""
        assert describe_scoped_catalog(frozenset({"geo"})) == describe_scoped_catalog(
            frozenset({"geo"}),
            EntmootConfig.model_fields["sandbox_catalog_description_max_chars"].default,
        )

    def test_the_notice_floor_never_fires_before_the_identical_limit(self):
        """The effective threshold is the greater of the two, so lowering the
        floor cannot make the notice fire on a verb's first run."""
        invoker = SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            max_identical_calls=5,
            repeat_effect_notice_floor=2,
        )

        assert invoker._repeat_effect_notice_at == 5


class TestTheReplayCacheConfigurationIsCoherent:
    """Requirement: a bad combination fails at load, not silently at run time."""

    def test_a_result_larger_than_the_whole_cache_is_rejected(self, monkeypatch):
        monkeypatch.setenv("ENTMOOT_SANDBOX_REPLAY_MAX_BYTES", str(512 * 1024))
        monkeypatch.setenv("ENTMOOT_SANDBOX_REPLAY_CACHE_MAX_BYTES", str(64 * 1024))

        with pytest.raises(ValueError, match="must not exceed"):
            EntmootConfig()

    def test_the_defaults_are_coherent(self):
        config = EntmootConfig()

        assert config.sandbox_replay_max_bytes <= config.sandbox_replay_cache_max_bytes


class TestThePromptsDescribeTheRealNotebook:
    """Requirement: what the agent is told it has matches what it is granted."""

    @pytest.mark.parametrize("module", GEOMETRY_MODULES)
    def test_the_data_science_preset_grants_the_geometry_libraries(self, module):
        granted = {
            spec.name for spec in SandboxConfig.for_data_science().allowed_modules
        }

        assert module in granted

    @pytest.mark.parametrize("module", GEOMETRY_MODULES)
    def test_the_predictor_image_has_them_through_the_science_library(self, module):
        """The claim the skill's predictor row makes, read off the dependency
        that puts them in the image rather than restated by hand."""
        declared = FANGORN_SCIENCE_PYPROJECT.read_text()

        assert f'"{module}>=' in declared, (
            f"the model-building skill tells the agent the predictor has {module}, but "
            f"fangorn.roots.geospatial.science no longer declares it"
        )

    @pytest.mark.parametrize("module", GEOMETRY_MODULES)
    def test_the_model_building_skill_names_them(self, module):
        """An agent told only "np, pd, sklearn" keeps hand-parsing WKT, so the
        capability lands unreachable on the one path that has it."""
        text = MODEL_BUILDING_SKILL.read_text()

        assert module in text, (
            f"the model-building skill enumerates each environment's libraries but "
            f"omits {module}, which the data-science preset grants"
        )

"""Tests for the harness's map-state stand-in and MapStateScorer."""

from __future__ import annotations

import json
import random

import httpx
import pytest

from fangorn.entmoot.domain.map_state_render import render_map_state
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from packages.tests.eval.harness.judges.map_state_scorer import MapStateScorer
from packages.tests.eval.harness.map_state_fixture import (
    MAP_STATE_CAPABILITY,
    MapStateFixture,
    map_state_spec,
)
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.runner import _run_execution, _scorers_for
from packages.tests.eval.harness.scenarios.loader import load_dataset
from packages.tests.eval.harness.scenarios.models import EvalScenario

_SCENARIO = EvalScenario(
    id="s",
    name="n",
    query="q",
    ground_truth={"must_name_layer": True, "must_name_style": "heatmap"},
    metadata={"map_state": {"style": "heatmap"}},
)


def _result(**fields) -> EvalResult:
    return EvalResult(scenario_id="s", model_id="m", **fields)


class TestFixture:
    def test_payload_is_one_entmoot_accepts_and_renders_the_codeword(self):
        fixture = MapStateFixture({"style": "heatmap"}, rng=random.Random(3))
        snapshot = UIStateSnapshot.model_validate(fixture.ui_state)
        text = render_map_state(snapshot, as_of="turn start")

        assert fixture.codeword in text
        assert "heatmap" in text
        assert snapshot.has_layers

    def test_capability_matches_entmoot(self):
        assert MAP_STATE_CAPABILITY == ClientCapability.MAP_STATE

    def test_spec_is_read_from_metadata(self):
        assert map_state_spec({}) is None
        assert map_state_spec({"map_state": True}) == {}
        assert map_state_spec({"map_state": {"style": "points"}}) == {"style": "points"}


class TestRunExecutionWiring:
    @pytest.mark.asyncio
    async def test_the_turn_declares_map_state_and_carries_ui_state(self):
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                bodies.append(json.loads(request.content))
                return httpx.Response(200, json={"execution_id": "e1"})
            if request.url.path.endswith("/status"):
                return httpx.Response(200, json={"status": "completed"})
            return httpx.Response(200, json=[])

        fixture = MapStateFixture()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await _run_execution(
                client=c,
                entmoot_url="http://entmoot",
                headers={},
                agent_id="a",
                messages=[{"role": "user", "content": "q"}],
                timeout=30,
                map_state=fixture,
            )

        params = bodies[0]["params"]
        assert params["client_capabilities"] == ["map_state"]
        assert params["ui_state"] == fixture.ui_state


class TestScorer:
    def test_map_state_scenarios_select_the_map_state_scorer(self):
        assert [type(s) for s in _scorers_for(_SCENARIO, [object()])] == [
            MapStateScorer
        ]

    @pytest.mark.asyncio
    async def test_naming_the_layer_and_style_passes(self):
        score = await MapStateScorer().score(
            _SCENARIO,
            _result(
                answer="One layer: 'Heron 2345 survey', drawn as a heatmap.",
                map_state_codeword="HERON 2345",
            ),
        )
        assert score.passed

    @pytest.mark.parametrize(
        "answer",
        [
            "Your map shows a heatmap.",  # no layer name
            "One layer: Heron 2345 survey.",  # no style
            "I can't see your map.",
        ],
    )
    @pytest.mark.asyncio
    async def test_a_missing_layer_or_style_fails(self, answer):
        score = await MapStateScorer().score(
            _SCENARIO, _result(answer=answer, map_state_codeword="HERON 2345")
        )
        assert not score.passed


class TestGoldenScenario:
    def test_golden_map_state_scenario_parses_and_builds(self):
        scenarios = [
            s for s in load_dataset("golden").scenarios if "map_state" in s.metadata
        ]
        assert [s.id for s in scenarios] == ["map_state_names_what_is_drawn"]
        spec = map_state_spec(scenarios[0].metadata)
        UIStateSnapshot.model_validate(MapStateFixture(spec).ui_state)

"""Tests for capabilities — introspectable ML capability objects.

Capabilities are dynamically-registered tools with no first-class SDK method,
so without an enumeration surface a code-native agent invents tool names
(``weather_predict``/``predict_weather``). ``capabilities`` closes that the
same way ``data.sources`` does — dir()/help()/introspection over the real set.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.capabilities import (
    CapabilitiesNamespace,
    CapabilityHandle,
)


def _page(results, has_more=False):
    """A PaginatedResponse-shaped stub (the tool results here are mocks)."""
    return SimpleNamespace(items=results, has_more=has_more, total=None)


def _tool(
    name, server_id="roots-mlops-capabilities", description="", title=None, schema=None
):
    """Build a ToolSearchResult-shaped stub the namespace can enumerate."""
    tool = MagicMock()
    tool.name = name
    tool.server_id = server_id
    tool.qualified_name = f"{server_id}_{name}"
    tool.description = description
    tool.title = title
    tool.input_schema = schema or {}
    result = MagicMock()
    result.tool = tool
    return result


def _caps(*results):
    inv = MagicMock()
    inv.list_capabilities = MagicMock(return_value=list(results))
    inv.invoke = MagicMock(return_value={"prediction": "clear"})
    return CapabilitiesNamespace(inv), inv


_WEATHER_SCHEMA = {
    "properties": {
        "temperature": {"type": "number", "description": "deg C"},
        "humidity": {"type": "integer"},
        "wind_speed": {"type": "number"},
        "pressure": {"type": "number"},
    },
    "required": ["temperature", "humidity", "wind_speed", "pressure"],
}


class TestDiscovery:
    def test_dir_lists_every_capability(self):
        c, _ = _caps(
            _tool("weather_classifier_24d4b4be"),
            _tool("CropYieldEstimator"),
        )
        names = dir(c)
        # Slugs are derived (snake_case, trailing version marker stripped).
        assert "weather_classifier_24d4b4be" in names
        assert "crop_yield_estimator" in names

    def test_enumeration_happens_once_and_is_cached(self):
        c, inv = _caps(_tool("weather_classifier_24d4b4be"))
        dir(c)
        _ = c.weather_classifier_24d4b4be
        assert inv.list_capabilities.call_count == 1

    def test_attribute_access_returns_callable_handle(self):
        c, _ = _caps(_tool("weather_classifier_24d4b4be"))
        assert isinstance(c.weather_classifier_24d4b4be, CapabilityHandle)

    def test_dir_keeps_a_capability_version_suffix(self):
        c, _ = _caps(_tool("crop_yield_predictor_v2"))

        assert "crop_yield_predictor_v2" in dir(c)
        assert isinstance(c.crop_yield_predictor_v2, CapabilityHandle)

    def test_dir_shows_a_capability_registered_after_listing(self):
        c, inv = _caps()
        inv.list_capabilities.side_effect = [[], [_tool("ui_weather")]]
        assert dir(c) == ["search", "unavailable"]

        assert dir(c) == ["search", "ui_weather", "unavailable"]

    @pytest.mark.parametrize("access", ["attribute", "subscript"])
    def test_a_capability_registered_after_listing_resolves(self, access):
        c, inv = _caps()
        inv.list_capabilities.side_effect = [[], [_tool("ui_weather")]]
        assert dir(c) == ["search", "unavailable"]

        handle = c.ui_weather if access == "attribute" else c["ui_weather"]

        assert isinstance(handle, CapabilityHandle)
        assert inv.list_capabilities.call_count == 2

    def test_empty_repr_is_honest(self):
        c, _ = _caps()
        assert "none registered" in repr(c)


class TestInvoke:
    def test_call_forwards_fields_to_qualified_name(self):
        c, inv = _caps(_tool("weather_classifier_24d4b4be", schema=_WEATHER_SCHEMA))
        c.weather_classifier_24d4b4be(
            temperature=22.1, humidity=45, wind_speed=12.5, pressure=1013
        )
        name, args = inv.invoke.call_args[0]
        assert name == "roots-mlops-capabilities_weather_classifier_24d4b4be"
        # The capability's own fields pass straight through — no fixed knobs.
        assert args == {
            "temperature": 22.1,
            "humidity": 45,
            "wind_speed": 12.5,
            "pressure": 1013,
        }

    def test_help_lists_input_fields(self):
        c, _ = _caps(_tool("weather_classifier_24d4b4be", schema=_WEATHER_SCHEMA))
        doc = c.weather_classifier_24d4b4be.__doc__
        for field in ("temperature", "humidity", "wind_speed", "pressure"):
            assert field in doc


class TestForgiving:
    def test_word_resolves_via_capability_description(self):
        """The agent reaches for a natural word ('weather') and it resolves
        because the capability describes itself that way — even though the slug
        is a uuid-suffixed name it could never guess. This is the fix for the
        hallucination (the agent had no way to discover the real name)."""
        c, _ = _caps(
            _tool(
                "weather_classifier_24d4b4be",
                description="Classifies weather conditions from sensor readings.",
                schema=_WEATHER_SCHEMA,
            )
        )
        handle = c.weather
        assert isinstance(handle, CapabilityHandle)
        assert (
            handle._qualified_name
            == "roots-mlops-capabilities_weather_classifier_24d4b4be"
        )

    def test_unique_substring_resolves(self):
        c, _ = _caps(_tool("crop_yield_predictor_v2"))
        assert isinstance(c.crop_yield, CapabilityHandle)

    def test_ambiguous_word_self_heals_naming_both(self):
        c, _ = _caps(
            _tool("alpha_model_1", description="Predicts flood risk."),
            _tool("beta_model_2", description="Estimates flood depth."),
        )
        with pytest.raises(AttributeError) as exc:
            _ = c.flood
        msg = str(exc.value)
        assert "No capability 'flood'" in msg
        assert "alpha_model_1" in msg and "beta_model_2" in msg

    def test_unknown_name_self_heals_with_suggestions(self):
        c, _ = _caps(_tool("weather_classifier_24d4b4be"))
        with pytest.raises(AttributeError) as exc:
            _ = c.nonexistent_thing
        msg = str(exc.value)
        assert "No capability 'nonexistent_thing'" in msg
        assert "dir(capabilities)" in msg

    def test_no_capabilities_message_is_honest(self):
        c, _ = _caps()
        with pytest.raises(AttributeError) as exc:
            _ = c.weather
        assert "No capabilities are registered" in str(exc.value)
        assert "automl skill" in str(exc.value)

    def test_private_attribute_raises_plain(self):
        c, _ = _caps(_tool("weather_classifier_24d4b4be"))
        with pytest.raises(AttributeError):
            _ = c._not_a_capability


class TestSearch:
    """capabilities.search(query) — ranked fallback returning callable handles.

    Same shape as data.sources.search: a ranked query (semantic when embeddings
    on, lexical otherwise) via search_group, scoped to the capabilities group,
    returning the SAME introspectable handles dir() exposes.
    """

    def test_search_returns_ranked_capability_handles(self):
        c, inv = _caps(
            _tool("weather_classifier_24d4b4be", description="Forecasts weather."),
            _tool("crop_yield_9f1c", description="Estimates crop yield."),
        )
        inv.search_group_page = MagicMock(
            return_value=_page([
                _tool("crop_yield_9f1c", description="Estimates crop yield."),
            ])
        )

        hits = c.search("harvest")

        assert [h._slug for h in hits] == ["crop_yield_9f1c"]
        assert all(isinstance(h, CapabilityHandle) for h in hits)
        query, group = inv.search_group_page.call_args[0]
        assert query == "harvest"
        assert group == "capabilities"

    def test_search_no_hits_returns_empty(self):
        c, inv = _caps(_tool("weather_classifier_24d4b4be", description="weather"))
        inv.search_group_page = MagicMock(return_value=_page([]))
        assert c.search("nothing matches") == []

    def test_search_is_discoverable_via_dir(self):
        c, _ = _caps(_tool("weather_classifier_24d4b4be"))
        assert "search" in dir(c)

"""Validation rules and defaults of the platform tool-control models."""

import pytest
from pydantic import ValidationError

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.tool_controls import (
    DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE,
    DEFAULT_TOOL_CALLS_PER_MINUTE,
    DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE,
    MAX_TOOL_CALLS_PER_MINUTE,
    ToolControlSettings,
    ToolControlUpdateRequest,
    ToolRateLimitDefaults,
)


class TestDefaults:
    def test_fresh_install_reports_the_defaults_at_revision_zero(self):
        settings = ToolControlSettings()
        assert settings.rate_limit.calls_per_minute == DEFAULT_TOOL_CALLS_PER_MINUTE
        assert settings.server_rate_limits == {}
        assert settings.tool_rate_limits == {}
        assert settings.revision == 0

    def test_unset_scopes_use_the_defaults(self):
        settings = ToolControlSettings()
        assert settings.tool_limit("roots-geospatial-esri_Query") == 400
        assert settings.server_limit("roots-geospatial-esri") == 100_000
        assert settings.rate_limit_defaults.tool == 400
        assert settings.rate_limit_defaults.server == 100_000

    def test_stored_limits_win_over_the_defaults(self):
        settings = ToolControlSettings(
            server_rate_limits={"roots-geospatial-esri": 7},
            tool_rate_limits={"roots-geospatial-esri_Query": 3},
        )
        assert settings.tool_limit("roots-geospatial-esri_Query") == 3
        assert settings.tool_limit("roots-geospatial-esri_Other") == 400
        assert settings.server_limit("roots-geospatial-esri") == 7
        assert settings.server_limit("roots-geospatial-ogc") == 100_000

    def test_injected_defaults_are_what_is_reported_and_applied(self):
        settings = ToolControlSettings(
            rate_limit_defaults=ToolRateLimitDefaults(tool=50, server=900)
        )
        assert settings.tool_limit("roots-geospatial-esri_Query") == 50
        assert settings.server_limit("roots-geospatial-esri") == 900

    def test_config_defaults_agree_with_the_domain_fallbacks(self):
        fields = EntmootConfig.model_fields
        assert (
            fields["tool_rate_limit_default_per_minute"].default
            == DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE
        )
        assert (
            fields["server_rate_limit_default_per_minute"].default
            == DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE
        )

    def test_the_deployment_can_override_the_defaults_by_env(self, monkeypatch):
        monkeypatch.setenv("ENTMOOT_TOOL_RATE_LIMIT_DEFAULT_PER_MINUTE", "1234")
        monkeypatch.setenv("ENTMOOT_SERVER_RATE_LIMIT_DEFAULT_PER_MINUTE", "5678")
        config = EntmootConfig()
        assert config.tool_rate_limit_default_per_minute == 1234
        assert config.server_rate_limit_default_per_minute == 5678


class TestScopedRateLimits:
    def test_valid_limits_are_accepted_and_ordered(self):
        settings = ToolControlSettings(
            server_rate_limits={"roots-geospatial-stac": 5, "roots-geospatial-esri": 9},
            tool_rate_limits={"roots-geospatial-esri_Query_Layer": 3},
        )
        assert list(settings.server_rate_limits) == [
            "roots-geospatial-esri",
            "roots-geospatial-stac",
        ]
        assert settings.tool_rate_limits == {"roots-geospatial-esri_Query_Layer": 3}

    @pytest.mark.parametrize(
        "key", ["", "a_b", "-x ", "has space", "dotted.id", "x" * 65]
    )
    def test_server_keys_the_gateway_never_produces_are_rejected(self, key: str):
        with pytest.raises(ValidationError, match="server id"):
            ToolControlSettings(server_rate_limits={key: 1})

    @pytest.mark.parametrize(
        "key",
        [
            "",
            "nounderscore",
            "roots-geospatial-esri_",
            "_Tool",
            "dotted.id_Tool",
            "roots-geospatial-esri_has space",
            "roots-geospatial-esri_" + "t" * 65,
        ],
    )
    def test_tool_keys_the_gateway_never_produces_are_rejected(self, key: str):
        with pytest.raises(ValidationError, match="tool name"):
            ToolControlSettings(tool_rate_limits={key: 1})

    @pytest.mark.parametrize("calls", [0, -1, MAX_TOOL_CALLS_PER_MINUTE + 1])
    def test_out_of_range_ceiling_rejected(self, calls: int):
        with pytest.raises(ValidationError, match="between 1 and"):
            ToolControlSettings(server_rate_limits={"roots-geospatial-esri": calls})


class TestUpdateRequest:
    @pytest.mark.parametrize("rate", [0, -1, MAX_TOOL_CALLS_PER_MINUTE + 1])
    def test_global_rate_out_of_range_rejected(self, rate: int):
        with pytest.raises(ValidationError):
            ToolControlUpdateRequest(expected_revision=0, calls_per_minute=rate)

    def test_unknown_fields_rejected(self):
        with pytest.raises(ValidationError):
            ToolControlUpdateRequest(
                expected_revision=0, calls_per_minute=10, surprise=True
            )

    def test_disabling_servers_is_not_part_of_the_contract(self):
        with pytest.raises(ValidationError):
            ToolControlUpdateRequest(
                expected_revision=0, calls_per_minute=10, disabled_servers=["x"]
            )

    def test_rate_is_required(self):
        with pytest.raises(ValidationError):
            ToolControlUpdateRequest(expected_revision=0)

    def test_request_distinguishes_omitted_from_empty(self):
        omitted = ToolControlUpdateRequest(expected_revision=0, calls_per_minute=5)
        cleared = ToolControlUpdateRequest(
            expected_revision=0,
            calls_per_minute=5,
            server_rate_limits={},
            tool_rate_limits={},
        )
        assert omitted.server_rate_limits is None
        assert omitted.tool_rate_limits is None
        assert cleared.server_rate_limits == {}
        assert cleared.tool_rate_limits == {}

    def test_request_validates_keys(self):
        with pytest.raises(ValidationError):
            ToolControlUpdateRequest(
                expected_revision=0,
                calls_per_minute=5,
                tool_rate_limits={"nounderscore": 1},
            )

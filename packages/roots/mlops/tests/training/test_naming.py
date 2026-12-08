"""Tests for the endpoint-name helper."""

from __future__ import annotations

import pytest

from fangorn.roots.mlops.training.naming import (
    endpoint_name_for,
    is_platform_owned_endpoint,
)


class TestEndpointNameFor:
    def test_snake_case_becomes_kebab_case(self):
        name = endpoint_name_for("classify_weather")
        assert name.startswith("mlops-serve-classify-weather-")

    def test_already_kebab_unchanged(self):
        name = endpoint_name_for("predict-trajectory")
        assert name.startswith("mlops-serve-predict-trajectory-")

    def test_mixed_case_lowered(self):
        name = endpoint_name_for("PredictTrajectory")
        assert name.startswith("mlops-serve-predicttrajectory-")

    def test_dots_become_hyphens(self):
        name = endpoint_name_for("v1.classifier.final")
        assert name.startswith("mlops-serve-v1-classifier")

    def test_collapses_consecutive_hyphens(self):
        name = endpoint_name_for("weather__classification")
        assert "weather-classific" in name
        assert "--" not in name

    def test_strips_leading_and_trailing_hyphens(self):
        name = endpoint_name_for("_weather_")
        assert name.startswith("mlops-serve-weather-")

    def test_uniqueness(self):
        """Each call produces a different name — endpoints are disposable."""
        names = {endpoint_name_for("classify_weather") for _ in range(10)}
        assert len(names) == 10

    def test_truncation_at_isvc_len_limit(self):
        long_name = "a" * 100
        out = endpoint_name_for(long_name)
        assert len(out) <= 39
        assert out.startswith("mlops-serve-")

    def test_truncation_does_not_leave_trailing_hyphen(self):
        name = "classify_weather_" + ("x" * 50)
        out = endpoint_name_for(name)
        assert not out.endswith("-")

    def test_suffix_is_hex(self):
        name = endpoint_name_for("test")
        suffix = name.rsplit("-", 1)[-1]
        assert len(suffix) == 6
        int(suffix, 16)  # raises if not valid hex

    def test_empty_raises(self):
        with pytest.raises(ValueError, match="non-empty"):
            endpoint_name_for("")

    def test_whitespace_only_raises(self):
        with pytest.raises(ValueError, match="non-empty"):
            endpoint_name_for("   ")

    def test_only_invalid_chars_raises(self):
        with pytest.raises(ValueError, match="no valid kebab-case"):
            endpoint_name_for("!!!")


class TestIsPlatformOwnedEndpoint:
    def test_platform_prefix_is_recognized(self):
        assert is_platform_owned_endpoint("mlops-serve-classify-weather-a1b2c3")

    def test_non_platform_name_rejected(self):
        assert not is_platform_owned_endpoint("weather-classification-v15")
        assert not is_platform_owned_endpoint("some-hand-deployed-isvc")

    def test_empty_rejected(self):
        assert not is_platform_owned_endpoint("")

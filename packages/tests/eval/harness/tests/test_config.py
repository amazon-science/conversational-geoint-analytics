"""Tests for eval harness configuration."""

import pytest
from pydantic import ValidationError

from packages.tests.eval.harness.config import (
    MODEL_REGISTRY,
    EvalConfig,
    get_pricing,
    resolve_model_id,
)


class TestResolveModelId:
    def test_registry_name(self):
        canonical, model_id = resolve_model_id("sonnet-4.6")
        assert canonical == "sonnet-4.6"
        assert "claude-sonnet-4-6" in model_id

    def test_alias(self):
        canonical, model_id = resolve_model_id("sonnet")
        assert canonical == "sonnet-5.5"

    def test_raw_bedrock_id(self):
        raw = "us.anthropic.claude-sonnet-4-6"
        canonical, model_id = resolve_model_id(raw)
        assert canonical == raw
        assert model_id == raw

    def test_unknown_raises(self):
        with pytest.raises(ValueError, match="Unknown model"):
            resolve_model_id("nonexistent")

    def test_all_registry_entries_resolve(self):
        for name in MODEL_REGISTRY:
            canonical, model_id = resolve_model_id(name)
            assert canonical == name
            assert model_id == MODEL_REGISTRY[name]["model_id"]


class TestGetPricing:
    def test_known_model(self):
        pricing = get_pricing("sonnet-4.6")
        assert pricing["input"] > 0
        assert pricing["output"] > 0

    def test_unknown_falls_back_to_default(self):
        pricing = get_pricing("unknown-model")
        assert pricing == get_pricing("unknown-model")
        assert "input" in pricing


class TestEvalPollTimeout:
    def test_default_matches_entmoot_execution_timeout(self, monkeypatch):
        monkeypatch.delenv("FANGORN_EVAL_POLL_TIMEOUT", raising=False)
        assert EvalConfig().eval_poll_timeout == 1740.0

    def test_env_overrides_default(self, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_POLL_TIMEOUT", "300")
        assert EvalConfig().eval_poll_timeout == 300.0

    @pytest.mark.parametrize("value", ["0", "-5"])
    def test_non_positive_env_value_rejected(self, monkeypatch, value):
        monkeypatch.setenv("FANGORN_EVAL_POLL_TIMEOUT", value)
        with pytest.raises(ValidationError, match="eval_poll_timeout"):
            EvalConfig()

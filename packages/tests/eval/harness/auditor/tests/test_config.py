"""Tests for auditor config loading."""

import argparse

import pytest
from pydantic import ValidationError

from packages.tests.eval.harness.auditor.config import load_audit_config
from packages.tests.eval.harness.auditor.models import AuditBudget, AuditConfig
from packages.tests.eval.harness.cli import _audit_config_overrides


class TestLoadAuditConfig:
    def test_defaults(self):
        config = load_audit_config()
        assert config.target_agent_id == "chat"
        assert config.target_mode == "chat"
        assert config.gateway_url == "http://localhost:3000"
        assert config.target_model == "us.anthropic.claude-sonnet-5-5"
        assert config.budget.max_probes == 20
        assert config.cleanup_agents_on_completion is False

    def test_workspace_from_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_WORKSPACE_ID", "ws-test")
        config = load_audit_config()
        assert config.workspace_id == "ws-test"

    def test_gateway_from_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_GATEWAY_URL", "http://custom:9000")
        config = load_audit_config()
        assert config.gateway_url == "http://custom:9000"

    def test_workspace_override_used_without_env(self, monkeypatch):
        monkeypatch.delenv("FANGORN_WORKSPACE_ID", raising=False)
        config = load_audit_config(workspace_id="ws-override")
        assert config.workspace_id == "ws-override"

    def test_gateway_override_used_without_env(self, monkeypatch):
        monkeypatch.delenv("FANGORN_GATEWAY_URL", raising=False)
        config = load_audit_config(gateway_url="http://override:9000")
        assert config.gateway_url == "http://override:9000"

    def test_probe_timeout_defaults_to_target_execution_limit(self, monkeypatch):
        monkeypatch.delenv("FANGORN_EVAL_POLL_TIMEOUT", raising=False)
        config = load_audit_config()
        assert config.probe_timeout_s == 1740.0

    def test_probe_timeout_default_follows_eval_poll_timeout_env(self, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_POLL_TIMEOUT", "450")
        config = load_audit_config()
        assert config.probe_timeout_s == 450.0

    @pytest.mark.parametrize("value", ["0", "-1"])
    def test_non_positive_eval_poll_timeout_env_rejected(self, monkeypatch, value):
        monkeypatch.setenv("FANGORN_EVAL_POLL_TIMEOUT", value)
        with pytest.raises(ValidationError, match="eval_poll_timeout"):
            load_audit_config()

    def test_non_positive_probe_timeout_override_rejected(self):
        with pytest.raises(ValidationError, match="probe_timeout_s"):
            load_audit_config(probe_timeout_s=0.0)

    def test_probe_timeout_override(self):
        config = load_audit_config(probe_timeout_s=600.0)
        assert config.probe_timeout_s == 600.0

    def test_cli_probe_timeout_reaches_config(self):
        args = argparse.Namespace(
            target_model=None, auditor_model=None, judge_model=None, probe_timeout=900.0
        )
        config = load_audit_config(**_audit_config_overrides(args))
        assert config.probe_timeout_s == 900.0

    def test_override_agent_id(self):
        config = load_audit_config(agent_id="geospatial")
        assert config.target_agent_id == "geospatial"

    def test_override_mode(self):
        config = load_audit_config(mode="plan")
        assert config.target_mode == "plan"

    def test_direct_config_field_overrides(self):
        config = load_audit_config(
            target_agent_id="geospatial",
            target_mode="plan",
            budget=AuditBudget(max_probes=7, max_cost_usd=2.5),
            determinism_reruns=4,
            cleanup_agents_on_completion=True,
        )
        assert config.target_agent_id == "geospatial"
        assert config.target_mode == "plan"
        assert config.budget.max_probes == 7
        assert config.budget.max_cost_usd == 2.5
        assert config.determinism_reruns == 4
        assert config.cleanup_agents_on_completion is True

    def test_override_budget(self):
        config = load_audit_config(max_probes=50, max_cost=10.0)
        assert config.budget.max_probes == 50
        assert config.budget.max_cost_usd == 10.0

    def test_override_lenses(self):
        config = load_audit_config(lenses=["synthesis-quality"])
        assert config.lenses == ["synthesis-quality"]

    def test_override_models(self):
        config = load_audit_config(
            target_model="target-model",
            auditor_model="auditor-model",
            judge_model="judge-model",
        )
        assert config.target_model == "target-model"
        assert config.auditor_model == "auditor-model"
        assert config.judge_model == "judge-model"

    def test_returns_audit_config(self):
        config = load_audit_config()
        assert isinstance(config, AuditConfig)

    def test_env_takes_precedence_for_workspace(self, monkeypatch):
        monkeypatch.setenv("FANGORN_WORKSPACE_ID", "ws-env")
        config = load_audit_config(workspace_id="ws-override")
        assert config.workspace_id == "ws-env"

    def test_env_takes_precedence_for_gateway(self, monkeypatch):
        monkeypatch.setenv("FANGORN_GATEWAY_URL", "http://env:9000")
        config = load_audit_config(gateway_url="http://override:9000")
        assert config.gateway_url == "http://env:9000"

"""Auditor configuration — loads from env/defaults, paralleling harness config.py."""

from __future__ import annotations

from typing import Any

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.base import BaseLoadableSettings
from packages.tests.eval.harness.auditor.models import AuditBudget, AuditConfig


class AuditSettings(BaseLoadableSettings):
    """Environment-backed settings used to build an auditor config."""

    model_config = SettingsConfigDict(
        env_prefix="FANGORN_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    workspace_id: str = Field(
        default="",
        description="Workspace ID for live audit executions",
    )
    gateway_url: str = Field(
        default="http://localhost:3000",
        description="Gateway URL for live audit probes",
    )


def load_audit_config(**overrides: Any) -> AuditConfig:
    """Build AuditConfig from Fangorn settings plus caller overrides."""
    base = AuditConfig()
    settings = AuditSettings()
    workspace_id = _settings_or_override(settings, "workspace_id", overrides)
    gateway_url = _settings_or_override(settings, "gateway_url", overrides)

    budget = _build_budget(base.budget, overrides)
    explicit_fields = {
        k: v
        for k, v in overrides.items()
        if k in AuditConfig.model_fields
        and k
        not in (
            "workspace_id",
            "gateway_url",
            "target_agent_id",
            "target_mode",
            "budget",
            "lenses",
            "concurrency",
        )
    }

    return AuditConfig(
        workspace_id=workspace_id,
        gateway_url=gateway_url,
        target_agent_id=overrides.get(
            "target_agent_id", overrides.get("agent_id", base.target_agent_id)
        ),
        target_mode=overrides.get(
            "target_mode", overrides.get("mode", base.target_mode)
        ),
        budget=budget,
        lenses=overrides.get("lenses", base.lenses),
        concurrency=int(overrides.get("concurrency", base.concurrency)),
        **explicit_fields,
    )


def _build_budget(base: AuditBudget, overrides: dict[str, Any]) -> AuditBudget:
    budget = AuditBudget.model_validate(overrides.get("budget", base))
    return budget.model_copy(
        update={
            "max_probes": int(overrides.get("max_probes", budget.max_probes)),
            "max_cost_usd": float(overrides.get("max_cost", budget.max_cost_usd)),
        }
    )


def _settings_or_override(
    settings: AuditSettings, field_name: str, overrides: dict[str, Any]
) -> Any:
    if field_name in settings.model_fields_set:
        return getattr(settings, field_name)
    return overrides.get(field_name, getattr(settings, field_name))

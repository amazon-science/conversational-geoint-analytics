"""Agent factory for DIRECT mode eval only.

This module builds Strands agents for local iteration (no cluster needed).
It is NOT used in --live mode, which invokes the full entmoot API end-to-end.

Two eval paths:
- Direct (this module): Strands Agent → Bedrock, fast iteration on prompts
- Live (runner._evaluate_scenario_live): entmoot API → worker → full system
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from strands import Agent

from fangorn.entmoot.infrastructure.observability.toolconfig_hook import (
    ToolConfigSizeHook,
)
from packages.tests.eval.harness.config import resolve_model_id
from packages.tests.eval.harness.hooks import EvalTelemetryHook

if TYPE_CHECKING:
    from strands.hooks.registry import HookProvider

DEFAULT_SYSTEM_PROMPT = (
    "You are a geospatial intelligence analyst. Answer questions accurately "
    "and concisely. Use available tools when needed."
)


def create_eval_agent(
    model_name: str,
    system_prompt: str = "",
    tools: list[Any] | None = None,
    hooks: list[HookProvider] | None = None,
) -> Agent:
    """Create a Strands Agent configured for evaluation.

    Args:
        model_name: Model registry name or raw Bedrock model ID.
        system_prompt: System prompt for the agent.
        tools: Tool list (Strands tool callables or tool definitions).
        hooks: Strands HookProviders (EvalTelemetryHook injected automatically).

    Returns:
        Configured Strands Agent ready for invocation.
    """
    from fangorn.entmoot.infrastructure.llm.model_factory import LLMModelFactory

    _, bedrock_model_id = resolve_model_id(model_name)

    model = LLMModelFactory().create_model(bedrock_model_id)

    effective_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT

    return Agent(
        name="eval-agent",
        model=model,
        tools=tools or [],
        system_prompt=effective_prompt,
        hooks=hooks or [],
    )


def create_eval_agent_with_telemetry(
    model_name: str,
    run_id: str,
    scenario_id: str,
    system_prompt: str = "",
    tools: list[Any] | None = None,
    extra_hooks: list[HookProvider] | None = None,
) -> tuple[Agent, EvalTelemetryHook, ToolConfigSizeHook]:
    """Create an eval agent with telemetry + toolConfig-size hooks pre-attached.

    Returns:
        Tuple of (agent, telemetry_hook, toolconfig_hook) so the caller can read
        token/tool metrics and peak toolConfig size after invocation.
    """
    telemetry_hook = EvalTelemetryHook(run_id=run_id, scenario_id=scenario_id)
    toolconfig_hook = ToolConfigSizeHook(execution_id=f"{run_id}:{scenario_id}")

    all_hooks: list[HookProvider] = [telemetry_hook, toolconfig_hook]
    if extra_hooks:
        all_hooks.extend(extra_hooks)

    agent = create_eval_agent(
        model_name=model_name,
        system_prompt=system_prompt,
        tools=tools,
        hooks=all_hooks,
    )

    return agent, telemetry_hook, toolconfig_hook

"""Provider-reported token usage rollups for eval and audit runs."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from packages.tests.eval.harness.config import MODEL_REGISTRY, resolve_model_id

if TYPE_CHECKING:
    from strands.hooks.events import AfterInvocationEvent
    from strands.hooks.registry import HookRegistry

ROLE_EVAL_AGENT = "eval_agent"
ROLE_TARGET_AGENT = "target_agent"
ROLE_AUDITOR_AGENT = "auditor_agent"
ROLE_JUDGE = "judge"

EXECUTION_ROLES = {ROLE_EVAL_AGENT, ROLE_TARGET_AGENT}


class TokenUsageRollup(BaseModel):
    """Token usage for one role/model pair.

    Counts are provider-reported only. The harness does not estimate or infer
    token usage from prompts, traces, or text length.
    """

    role: str = Field(description="eval_agent | target_agent | auditor_agent | judge")
    model_name: str = ""
    model_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    # Prompt-cache tiers, reported separately from (and in addition to)
    # ``input_tokens``, which counts only the uncached part of the prompt. They
    # are billed at different rates (see config.TOKEN_PRICING), so they are
    # carried through rather than folded into input.
    cache_read_input_tokens: int = 0
    cache_write_input_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_input_tokens
            + self.cache_write_input_tokens
        )


_ZERO_USAGE = {
    "input_tokens": 0,
    "output_tokens": 0,
    "cache_read_input_tokens": 0,
    "cache_write_input_tokens": 0,
}


def normalize_usage(usage: Mapping[str, Any] | None) -> dict[str, int]:
    """Normalize provider usage keys to split input/output/cache token counts.

    Accepts Bedrock Converse camelCase (``cacheReadInputTokens``), Entmoot's
    snake_case (``cache_read_input_tokens``), and Anthropic's
    ``cache_creation_input_tokens`` spelling for cache writes.
    """
    if not usage:
        return dict(_ZERO_USAGE)

    input_tokens = _coerce_int(
        _first_present(
            usage,
            "inputTokens",
            "input_tokens",
            "promptTokens",
            "prompt_tokens",
        )
    )
    output_tokens = _coerce_int(
        _first_present(
            usage,
            "outputTokens",
            "output_tokens",
            "completionTokens",
            "completion_tokens",
        )
    )
    cache_read = _coerce_int(
        _first_present(usage, "cacheReadInputTokens", "cache_read_input_tokens")
    )
    cache_write = _coerce_int(
        _first_present(
            usage,
            "cacheWriteInputTokens",
            "cache_write_input_tokens",
            "cache_creation_input_tokens",
        )
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_input_tokens": cache_read,
        "cache_write_input_tokens": cache_write,
    }


def rollup_from_usage(
    *,
    role: str,
    model_name: str = "",
    model_id: str = "",
    usage: Mapping[str, Any] | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> list[TokenUsageRollup]:
    """Create a rollup from provider usage or explicit provider token fields."""
    cache_read = cache_write = 0
    if usage is not None:
        normalized = normalize_usage(usage)
        input_count = normalized["input_tokens"]
        output_count = normalized["output_tokens"]
        cache_read = normalized["cache_read_input_tokens"]
        cache_write = normalized["cache_write_input_tokens"]
    else:
        input_count = _coerce_int(input_tokens)
        output_count = _coerce_int(output_tokens)

    if not (input_count or output_count or cache_read or cache_write):
        return []

    canonical_model, resolved_model_id = resolve_model_identity(
        model_name=model_name,
        model_id=model_id,
    )
    return [
        TokenUsageRollup(
            role=role,
            model_name=canonical_model,
            model_id=resolved_model_id,
            input_tokens=input_count,
            output_tokens=output_count,
            cache_read_input_tokens=cache_read,
            cache_write_input_tokens=cache_write,
        )
    ]


def merge_rollups(*rollup_groups: Iterable[Any]) -> list[TokenUsageRollup]:
    """Merge token rollups by role and model identity."""
    merged: dict[tuple[str, str], TokenUsageRollup] = {}

    for group in rollup_groups:
        for raw in group or []:
            rollup = _as_rollup(raw)
            key = (rollup.role, rollup.model_id or rollup.model_name)
            if key not in merged:
                merged[key] = TokenUsageRollup.model_validate(rollup.model_dump())
                continue
            current = merged[key]
            current.input_tokens += rollup.input_tokens
            current.output_tokens += rollup.output_tokens
            current.cache_read_input_tokens += rollup.cache_read_input_tokens
            current.cache_write_input_tokens += rollup.cache_write_input_tokens
            if not current.model_name and rollup.model_name:
                current.model_name = rollup.model_name
            if not current.model_id and rollup.model_id:
                current.model_id = rollup.model_id

    return sorted(
        merged.values(),
        key=lambda r: (r.role, r.model_name or r.model_id),
    )


def rollups_or_legacy(
    usage_rollups: Iterable[Any],
    *,
    role: str,
    model_name: str = "",
    model_id: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> list[TokenUsageRollup]:
    """Return structured rollups, falling back to legacy flat token fields."""
    merged = merge_rollups(usage_rollups)
    if merged:
        return merged
    return rollup_from_usage(
        role=role,
        model_name=model_name,
        model_id=model_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def total_input_tokens(rollups: Iterable[Any]) -> int:
    return sum(r.input_tokens for r in merge_rollups(rollups))


def total_output_tokens(rollups: Iterable[Any]) -> int:
    return sum(r.output_tokens for r in merge_rollups(rollups))


def total_cache_read_input_tokens(rollups: Iterable[Any]) -> int:
    return sum(r.cache_read_input_tokens for r in merge_rollups(rollups))


def total_cache_write_input_tokens(rollups: Iterable[Any]) -> int:
    return sum(r.cache_write_input_tokens for r in merge_rollups(rollups))


def total_tokens(rollups: Iterable[Any]) -> int:
    return sum(r.total_tokens for r in merge_rollups(rollups))


def format_usage_rollups(rollups: Iterable[Any], indent: str = "  ") -> str:
    """Format a compact multi-line token usage summary."""
    merged = merge_rollups(rollups)
    input_count = total_input_tokens(merged)
    output_count = total_output_tokens(merged)
    lines = [
        f"tokens: input={input_count} output={output_count}"
        f"{_cache_suffix(merged)} total={total_tokens(merged)}"
    ]
    for rollup in merged:
        model = rollup.model_name or rollup.model_id or "unknown"
        lines.append(
            f"{indent}{rollup.role}/{model}: "
            f"input={rollup.input_tokens} output={rollup.output_tokens}"
            f"{_cache_suffix([rollup])} total={rollup.total_tokens}"
        )
    return "\n".join(lines)


def _cache_suffix(rollups: Iterable[TokenUsageRollup]) -> str:
    """`` cache_read=N cache_write=M`` when any cache tier was used, else ""."""
    rollups = list(rollups)
    read = sum(r.cache_read_input_tokens for r in rollups)
    write = sum(r.cache_write_input_tokens for r in rollups)
    if not (read or write):
        return ""
    return f" cache_read={read} cache_write={write}"


def usage_rollups_to_rows(rollups: Iterable[Any]) -> list[dict[str, Any]]:
    """Convert rollups to row dicts for APIs and MLflow tables."""
    return [
        {
            **rollup.model_dump(),
            "total_tokens": rollup.total_tokens,
        }
        for rollup in merge_rollups(rollups)
    ]


def resolve_model_identity(model_name: str = "", model_id: str = "") -> tuple[str, str]:
    """Resolve model name/id while reverse-mapping known raw model IDs."""
    if model_id:
        registry_name = _model_name_for_id(model_id)
        if registry_name and (not model_name or model_name == model_id):
            return registry_name, model_id

    if model_name:
        try:
            canonical_model, resolved_model_id = resolve_model_id(model_name)
        except ValueError:
            canonical_model = model_name
            resolved_model_id = model_id or model_name
        if model_id:
            resolved_model_id = model_id
        return canonical_model, resolved_model_id

    if model_id:
        return _model_name_for_id(model_id) or model_id, model_id

    return "", ""


class TokenUsageCapture:
    """Strands HookProvider that captures provider usage after each invocation."""

    def __init__(
        self,
        *,
        role: str,
        model_name: str = "",
        model_id: str = "",
    ) -> None:
        self.role = role
        self.model_name, self.model_id = resolve_model_identity(model_name, model_id)
        self._rollups: list[TokenUsageRollup] = []

    def register_hooks(self, registry: HookRegistry) -> None:
        from strands.hooks.events import AfterInvocationEvent

        registry.add_callback(AfterInvocationEvent, self._on_after)

    def _on_after(self, event: AfterInvocationEvent) -> None:
        agent = getattr(event, "agent", None)
        metrics = getattr(agent, "event_loop_metrics", None)
        usage = getattr(metrics, "accumulated_usage", {}) if metrics else {}

        rollups = rollup_from_usage(
            role=self.role,
            model_name=self.model_name,
            model_id=self.model_id,
            usage=usage,
        )
        self._rollups.extend(rollups)

    @property
    def usage_rollups(self) -> list[TokenUsageRollup]:
        return merge_rollups(self._rollups)

    @property
    def total_input_tokens(self) -> int:
        return total_input_tokens(self._rollups)

    @property
    def total_output_tokens(self) -> int:
        return total_output_tokens(self._rollups)


def _as_rollup(raw: Any) -> TokenUsageRollup:
    if isinstance(raw, TokenUsageRollup):
        return raw
    return TokenUsageRollup.model_validate(raw)


def _first_present(usage: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in usage:
            return usage[key]
    return None


def _coerce_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _model_name_for_id(model_id: str) -> str:
    for name, metadata in MODEL_REGISTRY.items():
        if metadata.get("model_id") == model_id:
            return name
    return ""

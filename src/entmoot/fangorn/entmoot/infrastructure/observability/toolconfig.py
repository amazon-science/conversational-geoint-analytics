"""Per-tool token accounting for the Bedrock ``toolConfig`` block.

Every tool the agent can call is surfaced to Bedrock Converse as a
``toolSpec`` (name + description + JSON input schema). Those specs are
prepended to *every* request and can only grow over a session, so they
are the dominant, least-visible driver of context pressure in chat.

Authoritative token totals come from Bedrock itself: every Converse
response reports ``usage`` (input/output tokens) as counted by the model's
own tokenizer, and Strands surfaces the per-turn projected input total as
``projected_input_tokens``. The companion :class:`ToolConfigSizeHook` reads
those native figures and treats them as the source of truth for anything
that is a real token total (prompt size, window fraction).

What Bedrock does *not* give us is the *per-tool* slice of that total —
usage is reported for the whole prompt, not broken down by toolSpec. This
module fills only that gap: it estimates how many of the prompt's tokens
each individual tool schema contributes, so we can see which tools drive
context pressure. It is deliberately dependency-light — the counting core
is pure and stdlib-only so it can run offline against a captured
``toolConfig`` dump, in a unit test, or live inside a Strands hook. If
``tiktoken`` is installed it is used as a closer approximation; otherwise a
heuristic estimator is used. Neither is the exact Bedrock Anthropic
tokenizer, so treat the *per-tool breakdown* as an estimate (±~15%) — never
as a substitute for the native totals.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache

from pydantic import BaseModel, Field

try:
    import tiktoken
except ImportError:  # optional dependency; heuristic estimator is the fallback
    tiktoken = None

# Fallback context window when the caller does not pass one. Real deployments
# should thread ``EntmootConfig.model_context_window`` through so the fraction
# tracks the active model; this constant only guards standalone/offline use.
DEFAULT_CONTEXT_WINDOW = 200_000

_WORD_RE = re.compile(r"\w+|[^\w\s]")


@lru_cache(maxsize=1)
def _tiktoken_encoder():
    """Return a cached tiktoken encoder, or None if tiktoken is absent."""
    if tiktoken is None:
        return None
    try:
        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


def tokenizer_name() -> str:
    """Name of the tokenizer backing :func:`estimate_tokens`."""
    return "tiktoken:cl100k_base" if _tiktoken_encoder() is not None else "heuristic"


def estimate_tokens(text: str) -> int:
    """Estimate the token count of ``text``.

    Uses tiktoken (cl100k_base) when available, otherwise a word/punctuation
    heuristic that tends to land within ~15% of Bedrock's Anthropic counts
    for JSON tool schemas. Both are estimates, not authoritative counts.

    Args:
        text: The string to measure.

    Returns:
        Estimated token count (0 for empty input).
    """
    if not text:
        return 0
    encoder = _tiktoken_encoder()
    if encoder is not None:
        return len(encoder.encode(text))
    # Heuristic: count word runs and standalone punctuation, then nudge up
    # slightly since JSON structure (braces/quotes/colons) tokenizes densely.
    pieces = _WORD_RE.findall(text)
    return int(len(pieces) * 1.08) + 1


class ToolTokens(BaseModel):
    """Per-tool token breakdown of a single ``toolSpec``."""

    name: str = Field(description="Qualified tool name")
    description_tokens: int = Field(description="Tokens in the description text")
    schema_tokens: int = Field(description="Tokens in the JSON input schema")
    total_tokens: int = Field(
        description="Tokens for the full serialized toolSpec (name + wrapper included)"
    )


class ToolConfigReport(BaseModel):
    """Token accounting for a full ``toolConfig`` block."""

    tokenizer: str = Field(description="Tokenizer used to produce the estimate")
    tool_count: int = Field(description="Number of tools in the toolConfig")
    total_tokens: int = Field(description="Total estimated tokens for all toolSpecs")
    context_window: int = Field(
        default=DEFAULT_CONTEXT_WINDOW,
        description="Model context window used for the fraction calculation",
    )
    tools: list[ToolTokens] = Field(
        default_factory=list, description="Per-tool breakdown, largest first"
    )

    @property
    def window_fraction(self) -> float:
        """Fraction of the context window occupied by tool schemas."""
        if self.context_window <= 0:
            return 0.0
        return self.total_tokens / self.context_window

    def format_table(self, top: int | None = None) -> str:
        """Render a human-readable breakdown table.

        Args:
            top: Show only the ``top`` largest tools (None = all).
        """
        rows = self.tools[:top] if top else self.tools
        width = max((len(t.name) for t in rows), default=4)
        width = min(max(width, 4), 60)
        lines = [
            f"{'tool'.ljust(width)}  {'total':>7}  {'schema':>7}  {'desc':>6}",
            f"{'-' * width}  {'-' * 7}  {'-' * 7}  {'-' * 6}",
        ]
        for t in rows:
            name = t.name if len(t.name) <= width else t.name[: width - 1] + "…"
            lines.append(
                f"{name.ljust(width)}  {t.total_tokens:>7}  "
                f"{t.schema_tokens:>7}  {t.description_tokens:>6}"
            )
        if top and len(self.tools) > top:
            lines.append(f"… and {len(self.tools) - top} more")
        lines.append("")
        lines.append(
            f"{self.tool_count} tools · {self.total_tokens:,} tokens "
            f"({self.window_fraction:.1%} of {self.context_window:,}) "
            f"· tokenizer={self.tokenizer}"
        )
        return "\n".join(lines)


def _measure_spec(name: str, spec: dict) -> ToolTokens:
    """Measure a single ``toolSpec`` dict of shape {name, description, inputSchema}."""
    description = spec.get("description") or ""
    input_schema = spec.get("inputSchema") or {}
    description_tokens = estimate_tokens(description)
    schema_tokens = estimate_tokens(
        json.dumps(input_schema, separators=(",", ":"), sort_keys=True)
    )
    # Wire shape Bedrock receives: {"toolSpec": {...}}. Count the whole thing
    # so wrapper keys and the tool name are included in the total.
    total_tokens = estimate_tokens(
        json.dumps({"toolSpec": spec}, separators=(",", ":"), sort_keys=True)
    )
    return ToolTokens(
        name=name,
        description_tokens=description_tokens,
        schema_tokens=schema_tokens,
        total_tokens=total_tokens,
    )


def _normalize_specs(specs: object) -> dict[str, dict]:
    """Coerce assorted toolConfig shapes into a {name: toolSpec} mapping.

    Accepts:
      * ``{name: toolSpec}`` (Strands ``get_all_tools_config()``)
      * ``[toolSpec, ...]`` (list of inner specs)
      * ``[{"toolSpec": {...}}, ...]`` (Bedrock wire list)
      * ``{"tools": [...]}`` / ``{"toolConfig": {"tools": [...]}}`` (Bedrock request)
    """
    if isinstance(specs, dict) and "toolConfig" in specs:
        specs = specs["toolConfig"]
    if isinstance(specs, dict) and "tools" in specs:
        specs = specs["tools"]

    out: dict[str, dict] = {}
    if isinstance(specs, dict):
        for name, spec in specs.items():
            inner = spec.get("toolSpec", spec) if isinstance(spec, dict) else {}
            out[str(inner.get("name", name))] = inner
        return out
    if isinstance(specs, list):
        for i, item in enumerate(specs):
            if not isinstance(item, dict):
                continue
            inner = item.get("toolSpec", item)
            out[str(inner.get("name", f"tool_{i}"))] = inner
        return out
    raise TypeError(f"Unsupported toolConfig shape: {type(specs).__name__}")


def measure_tool_specs(
    specs: object,
    *,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
) -> ToolConfigReport:
    """Build a :class:`ToolConfigReport` from assorted toolConfig shapes.

    Args:
        specs: A toolConfig in any shape accepted by :func:`_normalize_specs`.
        context_window: Model context window for the fraction calculation.

    Returns:
        A report with per-tool breakdown sorted largest-first.
    """
    normalized = _normalize_specs(specs)
    tools = [_measure_spec(name, spec) for name, spec in normalized.items()]
    tools.sort(key=lambda t: t.total_tokens, reverse=True)
    return ToolConfigReport(
        tokenizer=tokenizer_name(),
        tool_count=len(tools),
        total_tokens=sum(t.total_tokens for t in tools),
        context_window=context_window,
        tools=tools,
    )


def measure_agent_toolconfig(
    agent: object,
    *,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
) -> ToolConfigReport:
    """Measure the live toolConfig of a Strands ``Agent``.

    Reads ``agent.tool_registry.get_all_tools_config()`` — the exact mapping
    Strands serializes into the Bedrock request — so the report reflects
    what the model actually receives at this moment (boot tools plus any
    tools hot-loaded via ``discover_tools``).
    """
    registry = agent.tool_registry  # type: ignore[attr-defined]
    return measure_tool_specs(
        registry.get_all_tools_config(), context_window=context_window
    )

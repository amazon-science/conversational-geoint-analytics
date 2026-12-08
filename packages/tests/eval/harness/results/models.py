"""Pydantic data models for eval results, runs, and baselines."""

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field

from packages.tests.eval.harness.token_usage import (
    EXECUTION_ROLES,
    ROLE_EVAL_AGENT,
    ROLE_TARGET_AGENT,
    TokenUsageRollup,
    merge_rollups,
    rollups_or_legacy,
    total_input_tokens,
    total_output_tokens,
)

# Aggregation bucket for tool failures on invented tool/server names.
UNKNOWN_TOOL_KEY = "<unknown tool>"


class JudgeScore(BaseModel):
    """Output from a single judge evaluation."""

    judge_name: str
    dimensions: dict[str, float] = Field(
        default_factory=dict,
        description="Dimension scores, e.g. {'completeness': 4, 'correctness': 5}",
    )
    overall: float = 0.0
    reasoning: str = ""
    passed: bool = False
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)


class ToolFailure(BaseModel):
    """One failed tool call observed during a run (see harness/diagnostics.py).

    Recorded whether or not the run recovered: a correct answer reached via a
    fallback is still a pass, but the broken tool is surfaced and counted.
    """

    tool: str = Field(
        description="Qualified tool name, e.g. roots-geospatial-location_Geocode"
    )
    failure_class: str = Field(description="INFRA | CODE | TOOL")
    message: str = Field(default="", description="Error text, truncated")
    via: Literal["direct", "sdk"] = Field(
        default="direct",
        description="direct: the tool call itself failed; sdk: a tool called "
        "from inside an execute_python cell raised through the sandbox SDK",
    )
    recovered: bool = Field(
        default=False,
        description="A later call to the same tool in the same result succeeded",
    )
    unknown_tool: bool = Field(
        default=False,
        description="The agent called a tool or server that does not exist (an "
        "invented name), as opposed to a real tool that failed",
    )

    @property
    def report_key(self) -> str:
        """Name to aggregate under: invented tool names share one bucket.

        An agent guessing at a missing capability can try dozens of invented
        names in one run; counting each separately buries real failures.
        """
        return UNKNOWN_TOOL_KEY if self.unknown_tool else self.tool

    @property
    def is_gating(self) -> bool:
        """Whether this failure should turn the trend check red on its own.

        A broken platform piece (INFRA/CODE) always gates. An agent misusing a
        tool (TOOL) gates only if it never got a working call afterwards; a
        recovered TOOL failure is reported and trended, not gated.
        """
        return self.failure_class != "TOOL" or not self.recovered


class EvalResult(BaseModel):
    """Result of evaluating one scenario in one run."""

    scenario_id: str
    model_id: str
    model_name: str = ""
    agent_id: str = ""
    topology: str = ""
    run_index: int = 0

    # Agent output
    answer: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tool_names: list[str] = Field(default_factory=list)
    # A capability build's SDK calls, the lead's and its workers', with their
    # results, from each turn's call log. Empty for any other scenario.
    sdk_calls: list[dict[str, Any]] = Field(default_factory=list)
    # Reference numbers of the CitationEvents the FINAL response published, i.e.
    # the citations Xylem accepted and the chat persisted. Numbers restart each
    # response, so earlier turns' citations do not back the final answer's
    # markers. Empty when the run cited nothing, and in direct mode.
    citation_numbers: list[int] = Field(default_factory=list)
    # A map-snapshot scenario's capture record (the harness answers
    # ui.snapshot() in place of a browser). Empty for any other scenario.
    ui_actions: list[str] = Field(default_factory=list)
    map_snapshots_answered: int = 0
    map_snapshot_codeword: str = ""
    # A map-state scenario's codeword: the layer title in the ui_state the
    # harness sent in place of a browser. Empty for any other scenario.
    map_state_codeword: str = ""

    # Metrics
    input_tokens: int = 0
    output_tokens: int = 0
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)
    duration_ms: int = 0

    # Peak single-turn input footprint (max over agent-loop turns of that
    # turn's input + cache_read + cache_write). Unlike ``input_tokens`` — which
    # sums every turn and so reflects cumulative volume — this is what a single
    # model call actually had to fit, i.e. the number that answers "does this
    # run fit a 200K context window?".
    peak_input_tokens: int = 0

    # Per-tool context contribution: tool_name -> estimated tokens that tool's
    # outputs added to the conversation (chars / 4 heuristic). Surfaces which
    # tools dump the most into context and drive window pressure.
    tool_output_tokens: dict[str, int] = Field(default_factory=dict)

    # Scores (two modes: 0-1 continuous for detection tasks, 1-5 for judge)
    detection_score: float = Field(
        default=0.0,
        description="0-1 continuous score (F1/accuracy for detection tasks)",
    )
    scores: list[JudgeScore] = Field(default_factory=list)
    composite_score: float = 0.0
    passed: bool = False

    # Trace
    trace_id: str | None = None
    otel_spans: list[dict[str, Any]] = Field(default_factory=list)

    # Why the model turn ended (end_turn/tool_use/max_tokens/...). None = unknown.
    stop_reason: str | None = None

    # True when the live runner's poll deadline cut off the final execution
    # before it reached a terminal state.
    timed_out: bool = False

    # Deterministic diagnostics (see harness/diagnostics.py). failure_class is
    # the primary mechanical failure family (INFRA/CODE/TOOL/CONTEXT/etc.) or
    # None; diagnostics lists every detected signal.
    failure_class: str | None = None
    diagnostics: list[str] = Field(default_factory=list)
    # Every failed tool call, structured, deduplicated by (tool, message).
    # Populated by run_diagnostics; does not by itself change pass/fail.
    tool_failures: list[ToolFailure] = Field(default_factory=list)

    # Context-pressure telemetry (direct mode): peak toolConfig cost observed.
    toolconfig_peak_tokens: int = 0
    toolconfig_peak_tool_count: int = 0

    # Errors
    errors: list[str] = Field(default_factory=list)

    @property
    def cost_usd(self) -> float:
        """Estimated execution-agent cost, including prompt-cache tiers.

        Judge/auditor token rollups are intentionally excluded. Pricing is an
        estimate from config.TOKEN_PRICING; token accounting is represented by
        usage_rollups.
        """
        from packages.tests.eval.harness.config import get_pricing

        if self.usage_rollups:
            cost = 0.0
            for rollup in self.usage_rollups:
                if rollup.role not in EXECUTION_ROLES:
                    continue
                pricing = get_pricing(rollup.model_name or self.model_name)
                cost += (
                    rollup.input_tokens * pricing["input"]
                    + rollup.output_tokens * pricing["output"]
                    + rollup.cache_read_input_tokens * pricing["cache_read"]
                    + rollup.cache_write_input_tokens * pricing["cache_write"]
                ) / 1000
            return cost

        pricing = get_pricing(self.model_name)
        return (
            self.input_tokens * pricing["input"] / 1000
            + self.output_tokens * pricing["output"] / 1000
        )

    def effective_usage_rollups(
        self, role: str = ROLE_EVAL_AGENT
    ) -> list[TokenUsageRollup]:
        """Return structured usage, falling back to legacy flat token fields."""
        return rollups_or_legacy(
            self.usage_rollups,
            role=role,
            model_name=self.model_name,
            model_id=self.model_id,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )

    @property
    def total_input_tokens(self) -> int:
        rollups = self.effective_usage_rollups()
        return total_input_tokens(rollups) if rollups else self.input_tokens

    @property
    def total_output_tokens(self) -> int:
        rollups = self.effective_usage_rollups()
        return total_output_tokens(rollups) if rollups else self.output_tokens


class EvalRun(BaseModel):
    """A complete eval run (all scenarios, one configuration)."""

    run_id: str = Field(description="UUID")
    timestamp: str = Field(description="ISO-8601")
    model_id: str
    model_name: str
    topology: str = ""
    dataset: str = Field(description="Dataset name used")
    config: dict[str, Any] = Field(default_factory=dict)
    results: list[EvalResult] = Field(default_factory=list)
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)

    @property
    def total_scenarios(self) -> int:
        return len(self.results)

    @property
    def pass_rate(self) -> float:
        if not self.results:
            return 0.0
        return sum(1 for r in self.results if r.passed) / len(self.results)

    @property
    def mean_score(self) -> float:
        if not self.results:
            return 0.0
        scores = [r.composite_score for r in self.results if r.composite_score > 0]
        return sum(scores) / len(scores) if scores else 0.0

    @property
    def total_cost_usd(self) -> float:
        return sum(r.cost_usd for r in self.results)

    @property
    def total_duration_ms(self) -> int:
        return sum(r.duration_ms for r in self.results)

    @property
    def peak_input_tokens(self) -> int:
        """Largest single-turn input footprint seen across all scenarios."""
        return max((r.peak_input_tokens for r in self.results), default=0)

    @property
    def runs_with_tool_failures(self) -> int:
        """Results (scenario runs) in which at least one tool call failed."""
        return sum(1 for r in self.results if r.tool_failures)

    @property
    def tool_failures_by_tool(self) -> dict[str, int]:
        """Failure count per tool, most frequent first.

        Invented tool names are counted under ``UNKNOWN_TOOL_KEY``.
        """
        counts = Counter(f.report_key for r in self.results for f in r.tool_failures)
        return dict(counts.most_common())

    @property
    def unknown_tool_names(self) -> int:
        """Distinct invented tool names the agent tried, across all results."""
        return len({
            f.tool for r in self.results for f in r.tool_failures if f.unknown_tool
        })

    @property
    def gating_tool_failure_runs(self) -> int:
        """Results with an INFRA/CODE failure or an unrecovered TOOL failure."""
        return sum(1 for r in self.results if any(f.is_gating for f in r.tool_failures))

    @property
    def gating_tool_failures_by_tool(self) -> dict[str, int]:
        """Gating failure count per tool (unknown tools bucketed), most first."""
        counts = Counter(
            f.report_key for r in self.results for f in r.tool_failures if f.is_gating
        )
        return dict(counts.most_common())

    @property
    def recovered_tool_failures_by_tool(self) -> dict[str, int]:
        """Recovered TOOL failure count per tool (unknown tools bucketed)."""
        counts = Counter(
            f.report_key
            for r in self.results
            for f in r.tool_failures
            if not f.is_gating
        )
        return dict(counts.most_common())

    @property
    def recovered_tool_failure_count(self) -> int:
        """Recovered TOOL failures (agent misuse it then corrected), all results."""
        return sum(1 for r in self.results for f in r.tool_failures if not f.is_gating)

    def scenario_pass_stability(self) -> dict[str, tuple[int, int]]:
        """Per-scenario (passes, runs) across repeated runs.

        With ``runs`` > 1 each scenario has multiple results; this reports how
        consistently it passed so a flaky scenario (e.g. 1/3) is distinguished
        from a stable one (3/3). Keyed by scenario_id.
        """
        agg: dict[str, list[bool]] = {}
        for r in self.results:
            agg.setdefault(r.scenario_id, []).append(r.passed)
        return {sid: (sum(p), len(p)) for sid, p in agg.items()}

    @property
    def flaky_scenarios(self) -> list[str]:
        """Scenarios that neither always passed nor always failed across runs."""
        return [
            sid
            for sid, (passes, total) in self.scenario_pass_stability().items()
            if 0 < passes < total
        ]

    def effective_usage_rollups(self) -> list[TokenUsageRollup]:
        """Return run rollups, synthesizing legacy result tokens if needed."""
        if self.usage_rollups:
            return merge_rollups(self.usage_rollups)

        role = ROLE_TARGET_AGENT if self.config.get("live") else ROLE_EVAL_AGENT
        return merge_rollups(
            *(r.effective_usage_rollups(role=role) for r in self.results)
        )

    @property
    def total_input_tokens(self) -> int:
        rollups = self.effective_usage_rollups()
        return (
            total_input_tokens(rollups)
            if rollups
            else sum(r.input_tokens for r in self.results)
        )

    @property
    def total_output_tokens(self) -> int:
        rollups = self.effective_usage_rollups()
        return (
            total_output_tokens(rollups)
            if rollups
            else sum(r.output_tokens for r in self.results)
        )


class Baseline(BaseModel):
    """A named baseline for comparison."""

    name: str
    created_at: str
    run: EvalRun


class RunIndexEntry(BaseModel):
    """Lightweight index entry for fast listing."""

    run_id: str
    timestamp: str
    model_name: str
    dataset: str
    total_scenarios: int = 0
    pass_rate: float = 0.0
    mean_score: float = 0.0
    total_cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)
    filename: str = ""

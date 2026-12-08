"""Build a drill-down trend report from exported eval runs.

The trend check (``trend.py``) reads only run-level aggregates, which hide the
things worth acting on: which scenarios flipped, which tools keep failing and
with what message, and which passes rest on a broken tool (the agent answered
from memory and the judge rewarded it). This module derives those from the
full exported runs (``runs/…`` objects) so ``report_html.py`` can render them.

Everything here is pure: records in, report model out.
"""

import re
from collections import Counter, defaultdict
from statistics import mean

from pydantic import BaseModel, Field

from packages.tests.eval.harness.results.export import RunRecord
from packages.tests.eval.harness.results.models import (
    UNKNOWN_TOOL_KEY,
    EvalResult,
    ToolFailure,
)

# Failure classes that mean a platform piece was broken, not the agent.
PLATFORM_FAILURE_CLASSES = frozenset({"INFRA", "CODE"})

STATUS_REGRESSED = "regressed"
STATUS_ALWAYS_FAILING = "always failing"
STATUS_FLAKY = "flaky"
STATUS_RECOVERED = "recovered"
STATUS_NEW = "new"
STATUS_STABLE = "stable"
STATUS_GONE = "not in latest"

# Display/sort order: what needs attention first.
SCENARIO_STATUS_ORDER = (
    STATUS_REGRESSED,
    STATUS_ALWAYS_FAILING,
    STATUS_FLAKY,
    STATUS_RECOVERED,
    STATUS_NEW,
    STATUS_GONE,
    STATUS_STABLE,
)

FAILURE_NEW = "new"
FAILURE_PERSISTENT = "persistent"
FAILURE_RESOLVED = "resolved"

_MESSAGE_LIMIT = 200
_REASONING_LIMIT = 600
_ID_PATTERNS = (
    (re.compile(r"\bcedar-[0-9a-f]{6,}\b"), "cedar-<id>"),
    (re.compile(r"\bws-[0-9a-f]{6,}\b"), "ws-<id>"),
    (
        re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
        "<uuid>",
    ),
    (re.compile(r"\b[0-9a-f]{16,}\b"), "<hex>"),
)
_UNKNOWN_TOOL_MESSAGE = "agent called a tool or server that does not exist"
_EXAMPLE_LIMIT = 8
# Some MCP errors arrive wrapped in a stringified content block.
_WRAPPER = re.compile(r"^\{'text':\s*'")


class SweepPoint(BaseModel):
    """Run-level numbers for one sweep of one dataset."""

    run_id: str
    timestamp: str
    git_sha: str = ""
    results: int
    pass_rate: float
    mean_score: float
    dimensions: dict[str, float] = Field(default_factory=dict)
    broken_tool_passes: int = 0
    gating_tool_failure_runs: int = 0
    recovered_tool_failures: int = 0
    unknown_tool_calls: int = 0
    thrash_runs: int = 0
    timed_out_runs: int = 0
    p50_duration_s: float = 0.0
    p95_duration_s: float = 0.0
    total_cost_usd: float = 0.0
    total_tokens: int = 0

    @property
    def label(self) -> str:
        """Short x-axis label: ``MM-DD sha``."""
        return f"{self.timestamp[5:10]} {self.git_sha[:7]}".strip()


class ScenarioCell(BaseModel):
    """One scenario in one sweep, aggregated over its repeated runs."""

    passes: int
    runs: int
    mean_score: float
    failure_classes: list[str] = Field(default_factory=list)
    reasoning: list[str] = Field(default_factory=list)


class ScenarioRow(BaseModel):
    """One scenario across sweeps (``None`` where a sweep did not run it)."""

    scenario_id: str
    status: str
    cells: list[ScenarioCell | None]


class FailureRow(BaseModel):
    """One distinct tool failure (tool, class, normalized message) across sweeps."""

    tool: str
    failure_class: str
    message: str
    status: str
    counts: list[int]
    latest_recovered: int = 0
    unknown_tool: bool = False
    scenarios: list[str] = Field(default_factory=list)
    examples: list[str] = Field(
        default_factory=list,
        description="Invented tool names seen in the latest sweep (unknown_tool)",
    )


class BrokenToolPass(BaseModel):
    """A passing result whose platform tool call failed and never recovered."""

    scenario_id: str
    run_index: int
    score: float
    tools: list[str]
    reasoning: str = ""


class ScenarioCost(BaseModel):
    """Mean duration and tokens of one scenario in the latest sweep."""

    scenario_id: str
    mean_duration_s: float
    mean_tokens: float
    max_tool_calls: int


class DatasetReport(BaseModel):
    """Everything the report shows for one dataset."""

    dataset: str
    model_name: str
    sweeps: list[SweepPoint]
    scenarios: list[ScenarioRow]
    failures: list[FailureRow]
    broken_tool_passes: list[BrokenToolPass]
    slowest: list[ScenarioCost]
    context_by_tool: dict[str, int]


class TrendReport(BaseModel):
    """The full report: one section per dataset."""

    generated_at: str
    datasets: list[DatasetReport]


def build_report(
    records: list[RunRecord],
    *,
    datasets: list[str] | None = None,
    max_sweeps: int = 8,
    generated_at: str = "",
) -> TrendReport:
    """Build the report from exported run records.

    Args:
        records: Exported runs, any order, any datasets.
        datasets: Datasets to include, in display order; all present if None.
        max_sweeps: Newest sweeps per dataset to include.
        generated_at: Timestamp to stamp on the report.

    Returns:
        The report. Each dataset uses only its newest model's sweeps, so a model
        switch does not read as a regression.
    """
    by_dataset: dict[str, list[RunRecord]] = defaultdict(list)
    for record in records:
        by_dataset[record.summary.dataset].append(record)
    names = datasets or sorted(by_dataset)
    sections = [
        _dataset_report(name, by_dataset[name], max_sweeps)
        for name in names
        if by_dataset.get(name)
    ]
    return TrendReport(generated_at=generated_at, datasets=sections)


def normalize_message(message: str) -> str:
    """Collapse per-run identifiers so the same failure groups together.

    Args:
        message: Raw tool error text.

    Returns:
        The message with dataset/workspace ids, UUIDs and long hex replaced by
        placeholders, unwrapped from a stringified content block, and clipped.
    """
    text = _WRAPPER.sub("", message.strip())
    for pattern, placeholder in _ID_PATTERNS:
        text = pattern.sub(placeholder, text)
    return _clip(text, _MESSAGE_LIMIT)


def is_broken_tool_pass(result: EvalResult) -> bool:
    """Whether a result passed despite an unrecovered platform tool failure."""
    return result.passed and bool(_broken_platform_failures(result))


def _broken_platform_failures(result: EvalResult) -> list[ToolFailure]:
    return [
        f
        for f in result.tool_failures
        if f.failure_class in PLATFORM_FAILURE_CLASSES and not f.recovered
    ]


def _dataset_report(
    dataset: str, records: list[RunRecord], max_sweeps: int
) -> DatasetReport:
    ordered = sorted(records, key=lambda r: r.summary.run_at)
    model = ordered[-1].summary.model_name
    ordered = [r for r in ordered if r.summary.model_name == model][-max_sweeps:]
    latest = ordered[-1].run.results
    return DatasetReport(
        dataset=dataset,
        model_name=model,
        sweeps=[_sweep_point(r) for r in ordered],
        scenarios=_scenario_rows(ordered),
        failures=_failure_rows(ordered),
        broken_tool_passes=_broken_tool_passes(latest),
        slowest=_slowest(latest),
        context_by_tool=_context_by_tool(latest),
    )


def _sweep_point(record: RunRecord) -> SweepPoint:
    summary = record.summary
    results = record.run.results
    dims: dict[str, list[float]] = defaultdict(list)
    for result in results:
        for score in result.scores:
            for name, value in score.dimensions.items():
                dims[name].append(value)
    durations = sorted(r.duration_ms / 1000 for r in results)
    return SweepPoint(
        run_id=summary.run_id,
        timestamp=summary.timestamp,
        git_sha=summary.git_sha,
        results=len(results),
        pass_rate=summary.pass_rate,
        mean_score=summary.mean_score,
        dimensions={name: mean(values) for name, values in sorted(dims.items())},
        broken_tool_passes=sum(is_broken_tool_pass(r) for r in results),
        gating_tool_failure_runs=summary.gating_tool_failure_runs,
        recovered_tool_failures=summary.recovered_tool_failure_count,
        unknown_tool_calls=sum(
            f.unknown_tool for r in results for f in r.tool_failures
        ),
        thrash_runs=sum(r.failure_class == "THRASH" for r in results),
        timed_out_runs=sum(r.timed_out for r in results),
        p50_duration_s=_percentile(durations, 0.5),
        p95_duration_s=_percentile(durations, 0.95),
        total_cost_usd=summary.total_cost_usd,
        total_tokens=summary.total_input_tokens + summary.total_output_tokens,
    )


def _scenario_rows(records: list[RunRecord]) -> list[ScenarioRow]:
    grids: list[dict[str, list[EvalResult]]] = []
    for record in records:
        grid: dict[str, list[EvalResult]] = defaultdict(list)
        for result in record.run.results:
            grid[result.scenario_id].append(result)
        grids.append(grid)

    rows = []
    for scenario_id in sorted(set().union(*grids)):
        cells = [_cell(g[scenario_id]) if scenario_id in g else None for g in grids]
        rows.append(
            ScenarioRow(
                scenario_id=scenario_id, status=_scenario_status(cells), cells=cells
            )
        )
    order = {status: i for i, status in enumerate(SCENARIO_STATUS_ORDER)}
    return sorted(rows, key=lambda row: (order[row.status], row.scenario_id))


def _cell(results: list[EvalResult]) -> ScenarioCell:
    return ScenarioCell(
        passes=sum(r.passed for r in results),
        runs=len(results),
        mean_score=mean(r.composite_score for r in results),
        failure_classes=sorted({r.failure_class for r in results if r.failure_class}),
        reasoning=[
            _clip(r.scores[0].reasoning, _REASONING_LIMIT) for r in results if r.scores
        ],
    )


def _scenario_status(cells: list[ScenarioCell | None]) -> str:
    present = [c for c in cells if c is not None]
    latest = cells[-1]
    if latest is None:
        return STATUS_GONE
    if len(present) == 1:
        return STATUS_NEW
    previous = present[-2]
    latest_rate = latest.passes / latest.runs
    previous_rate = previous.passes / previous.runs
    if latest_rate < previous_rate:
        return STATUS_REGRESSED
    if all(c.passes < c.runs for c in present):
        return STATUS_ALWAYS_FAILING
    if latest_rate > previous_rate:
        return STATUS_RECOVERED
    if latest.passes < latest.runs:
        return STATUS_FLAKY
    return STATUS_STABLE


def _failure_rows(records: list[RunRecord]) -> list[FailureRow]:
    sweeps = len(records)
    counts: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0] * sweeps)
    unknown: dict[tuple[str, str, str], bool] = {}
    latest_recovered: Counter[tuple[str, str, str]] = Counter()
    scenarios: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    examples: dict[tuple[str, str, str], Counter[str]] = defaultdict(Counter)

    for i, record in enumerate(records):
        for result in record.run.results:
            for failure in result.tool_failures:
                key = _failure_key(failure)
                counts[key][i] += 1
                unknown[key] = failure.unknown_tool
                if i == sweeps - 1:
                    scenarios[key].add(result.scenario_id)
                    latest_recovered[key] += failure.recovered
                    if failure.unknown_tool:
                        examples[key][failure.tool] += 1

    rows = [
        FailureRow(
            tool=tool,
            failure_class=failure_class,
            message=message,
            status=_failure_status(series),
            counts=series,
            latest_recovered=latest_recovered[(tool, failure_class, message)],
            unknown_tool=unknown[(tool, failure_class, message)],
            scenarios=sorted(scenarios[(tool, failure_class, message)]),
            examples=[
                name
                for name, _ in examples[(tool, failure_class, message)].most_common(
                    _EXAMPLE_LIMIT
                )
            ],
        )
        for (tool, failure_class, message), series in counts.items()
    ]
    order = {FAILURE_NEW: 0, FAILURE_PERSISTENT: 1, FAILURE_RESOLVED: 2}
    return sorted(
        rows,
        key=lambda r: (
            r.status == FAILURE_RESOLVED,
            r.failure_class not in PLATFORM_FAILURE_CLASSES,
            -r.counts[-1],
            order[r.status],
            r.tool,
        ),
    )


def _failure_key(failure: ToolFailure) -> tuple[str, str, str]:
    """Group key: invented names share one row, like the trend check's bucket."""
    if failure.unknown_tool:
        return (UNKNOWN_TOOL_KEY, failure.failure_class, _UNKNOWN_TOOL_MESSAGE)
    return (failure.tool, failure.failure_class, normalize_message(failure.message))


def _failure_status(series: list[int]) -> str:
    if series[-1] == 0:
        return FAILURE_RESOLVED
    if any(series[:-1]):
        return FAILURE_PERSISTENT
    return FAILURE_NEW


def _broken_tool_passes(results: list[EvalResult]) -> list[BrokenToolPass]:
    passes = [
        BrokenToolPass(
            scenario_id=r.scenario_id,
            run_index=r.run_index,
            score=r.composite_score,
            tools=sorted({f.tool for f in _broken_platform_failures(r)}),
            reasoning=_clip(r.scores[0].reasoning, _REASONING_LIMIT)
            if r.scores
            else "",
        )
        for r in results
        if is_broken_tool_pass(r)
    ]
    return sorted(passes, key=lambda p: (p.scenario_id, p.run_index))


def _slowest(results: list[EvalResult], limit: int = 10) -> list[ScenarioCost]:
    grouped: dict[str, list[EvalResult]] = defaultdict(list)
    for result in results:
        grouped[result.scenario_id].append(result)
    costs = [
        ScenarioCost(
            scenario_id=scenario_id,
            mean_duration_s=mean(r.duration_ms for r in rs) / 1000,
            mean_tokens=mean(r.total_input_tokens + r.total_output_tokens for r in rs),
            max_tool_calls=max(len(r.tool_names) for r in rs),
        )
        for scenario_id, rs in grouped.items()
    ]
    return sorted(costs, key=lambda c: c.mean_duration_s, reverse=True)[:limit]


def _context_by_tool(results: list[EvalResult], limit: int = 10) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for result in results:
        totals.update(result.tool_output_tokens)
    return dict(totals.most_common(limit))


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, int(len(sorted_values) * fraction))
    return sorted_values[index]


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"

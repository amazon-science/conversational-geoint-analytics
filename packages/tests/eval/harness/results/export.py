"""Durable S3 export of eval runs for long-term trend tracking.

MLflow on an ephemeral environment is a browsing surface, not a system of
record: its schema can be reset and its environment torn down. Each run is
therefore also written to an S3 bucket that outlives both, as two objects:

- ``{prefix}/runs/dataset={ds}/date={YYYY-MM-DD}/{run_id}.json`` — the full
  ``EvalRun`` plus its summary, for drill-down.
- ``{prefix}/summaries/dataset={ds}/date={YYYY-MM-DD}/{run_id}.json`` — the
  flat ``EvalRunSummary`` only, which is what trend checks read.

The Hive-style ``key=value`` partitions let Athena or DuckDB query the
summaries directly. The writer needs ``s3:PutObject`` only; it never reads back.
"""

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from packages.tests.eval.harness.config import EvalConfig
from packages.tests.eval.harness.results.models import EvalRun
from packages.tests.eval.harness.token_usage import (
    EXECUTION_ROLES,
    ROLE_JUDGE,
)

# v2: cache-tier token counts and tool-failure counts. Every v2 field has a
# default, so v1 summaries still load (and read as "no failures recorded").
# v3: tool failures split into gating (INFRA/CODE, unrecovered TOOL) and
# recovered TOOL counts. A v1/v2 summary has no split, so on load all of its
# tool failures are treated as gating — the conservative reading.
# v4: failures on invented tool/server names are TOOL (not INFRA) and counted
# under one "<unknown tool>" bucket in the by-tool maps; `unknown_tool_names`
# is the distinct count. Older summaries load with unknown_tool_names = 0.
SUMMARY_SCHEMA_VERSION = 4

_UNSAFE_KEY_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


class ScenarioSummary(BaseModel):
    """Per-scenario aggregate across repeated runs."""

    passes: int
    runs: int
    mean_score: float
    tool_failures: int = 0
    gating_tool_failures: int = 0
    recovered_tool_failures: int = 0


class EvalRunSummary(BaseModel):
    """Flat, small summary of one eval run — the unit of trend tracking."""

    schema_version: int = SUMMARY_SCHEMA_VERSION
    run_id: str
    timestamp: str
    dataset: str
    model_name: str
    model_id: str
    mode: str = ""
    runs_per_scenario: int = 1
    total_results: int
    unique_scenarios: int
    pass_rate: float
    mean_score: float
    flaky_scenario_count: int
    total_input_tokens: int
    total_output_tokens: int
    total_cache_read_input_tokens: int = 0
    total_cache_write_input_tokens: int = 0
    judge_input_tokens: int = 0
    judge_output_tokens: int = 0
    judge_cache_read_input_tokens: int = 0
    judge_cache_write_input_tokens: int = 0
    runs_with_tool_failures: int = 0
    tool_failure_count: int = 0
    tool_failures_by_tool: dict[str, int] = Field(default_factory=dict)
    gating_tool_failure_runs: int = 0
    gating_tool_failures_by_tool: dict[str, int] = Field(default_factory=dict)
    recovered_tool_failure_count: int = 0
    recovered_tool_failures_by_tool: dict[str, int] = Field(default_factory=dict)
    unknown_tool_names: int = 0
    total_cost_usd: float
    total_duration_ms: int
    git_sha: str = ""
    git_branch: str = ""
    pipeline_id: str = ""
    mlflow_run_id: str = ""
    per_scenario: dict[str, ScenarioSummary] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _pre_split_failures_gate(self) -> "EvalRunSummary":
        """Treat every tool failure in a pre-v3 summary as gating."""
        if self.schema_version < 3:
            self.gating_tool_failure_runs = self.runs_with_tool_failures
            self.gating_tool_failures_by_tool = dict(self.tool_failures_by_tool)
            self.recovered_tool_failure_count = 0
            self.recovered_tool_failures_by_tool = {}
            for scenario in self.per_scenario.values():
                scenario.gating_tool_failures = scenario.tool_failures
                scenario.recovered_tool_failures = 0
        return self

    @property
    def run_at(self) -> datetime:
        """Run timestamp as an aware UTC datetime."""
        return _parse_timestamp(self.timestamp)

    @property
    def run_date(self) -> date:
        """UTC date of the run, used as the S3 date partition."""
        return self.run_at.date()


class Provenance(BaseModel):
    """Where a run came from: git commit/branch and CI pipeline."""

    git_sha: str = ""
    git_branch: str = ""
    pipeline_id: str = ""

    @classmethod
    def from_env(cls) -> "Provenance":
        """Read ``FANGORN_EVAL_*`` (preferred) or GitLab ``CI_*`` via EvalConfig."""
        config = EvalConfig()
        return cls(
            git_sha=config.eval_git_sha,
            git_branch=config.eval_git_branch,
            pipeline_id=config.eval_pipeline_id,
        )

    @classmethod
    def of(cls, summary: EvalRunSummary) -> "Provenance":
        """The provenance recorded on an existing summary."""
        return cls(
            git_sha=summary.git_sha,
            git_branch=summary.git_branch,
            pipeline_id=summary.pipeline_id,
        )


class S3Location(BaseModel):
    """A parsed ``s3://bucket[/prefix]`` URI."""

    bucket: str
    prefix: str = ""

    def key(self, *parts: str) -> str:
        """Join ``parts`` under the prefix into an object key."""
        return "/".join(p for p in (self.prefix, *parts) if p)


def parse_s3_uri(uri: str) -> S3Location:
    """Parse an ``s3://bucket[/prefix]`` URI.

    Args:
        uri: The URI to parse. A trailing slash on the prefix is ignored.

    Returns:
        The bucket and normalized prefix.

    Raises:
        ValueError: If the URI is not an ``s3://`` URI with a bucket.
    """
    if not uri.startswith("s3://"):
        raise ValueError(f"Not an s3:// URI: {uri!r}")
    bucket, _, prefix = uri[len("s3://") :].partition("/")
    if not bucket:
        raise ValueError(f"S3 URI has no bucket: {uri!r}")
    return S3Location(bucket=bucket, prefix=prefix.strip("/"))


def sanitize_dataset(dataset: str) -> str:
    """Make a dataset name safe for an S3 key partition value.

    Tag-filtered runs are named like ``golden[smoke]``; brackets, plus signs
    and other punctuation collapse to ``_`` so ``golden[smoke]`` becomes
    ``golden_smoke``.
    """
    return _UNSAFE_KEY_CHARS.sub("_", dataset).strip("_") or "unknown"


def build_summary(
    run: EvalRun, *, provenance: "Provenance | None" = None
) -> EvalRunSummary:
    """Summarize an eval run, stamping git/CI metadata from the environment.

    ``FANGORN_EVAL_*`` variables take precedence over GitLab's ``CI_*`` ones:
    an in-cluster Job has no ``CI_*`` variables, so the pipeline that submits
    it passes them through explicitly.

    Args:
        run: The completed eval run.
        provenance: Git/CI metadata to stamp instead of the environment's —
            a re-export (``reclassify``) keeps the original run's.

    Returns:
        The flat summary.
    """
    stamp = provenance or Provenance.from_env()
    # (passed, score, failures, gating failures) per result.
    per_scenario: dict[str, list[tuple[bool, float, int, int]]] = {}
    for result in run.results:
        per_scenario.setdefault(result.scenario_id, []).append((
            result.passed,
            result.composite_score,
            len(result.tool_failures),
            sum(1 for f in result.tool_failures if f.is_gating),
        ))

    # [input, output, cache_read, cache_write] per role family.
    execution = [0, 0, 0, 0]
    judge = [0, 0, 0, 0]
    for rollup in run.effective_usage_rollups():
        if rollup.role in EXECUTION_ROLES:
            target = execution
        elif rollup.role == ROLE_JUDGE:
            target = judge
        else:
            continue
        for i, count in enumerate((
            rollup.input_tokens,
            rollup.output_tokens,
            rollup.cache_read_input_tokens,
            rollup.cache_write_input_tokens,
        )):
            target[i] += count
    by_tool = run.tool_failures_by_tool

    return EvalRunSummary(
        run_id=run.run_id,
        timestamp=run.timestamp,
        dataset=run.dataset,
        model_name=run.model_name,
        model_id=run.model_id,
        mode=str(run.config.get("mode") or ""),
        runs_per_scenario=int(run.config.get("runs_per_scenario") or 1),
        total_results=run.total_scenarios,
        unique_scenarios=len(per_scenario),
        pass_rate=run.pass_rate,
        mean_score=run.mean_score,
        flaky_scenario_count=len(run.flaky_scenarios),
        total_input_tokens=execution[0],
        total_output_tokens=execution[1],
        total_cache_read_input_tokens=execution[2],
        total_cache_write_input_tokens=execution[3],
        judge_input_tokens=judge[0],
        judge_output_tokens=judge[1],
        judge_cache_read_input_tokens=judge[2],
        judge_cache_write_input_tokens=judge[3],
        runs_with_tool_failures=run.runs_with_tool_failures,
        tool_failure_count=sum(by_tool.values()),
        tool_failures_by_tool=by_tool,
        gating_tool_failure_runs=run.gating_tool_failure_runs,
        gating_tool_failures_by_tool=run.gating_tool_failures_by_tool,
        recovered_tool_failure_count=run.recovered_tool_failure_count,
        recovered_tool_failures_by_tool=run.recovered_tool_failures_by_tool,
        total_cost_usd=run.total_cost_usd,
        total_duration_ms=run.total_duration_ms,
        unknown_tool_names=run.unknown_tool_names,
        git_sha=stamp.git_sha,
        git_branch=stamp.git_branch,
        pipeline_id=stamp.pipeline_id,
        mlflow_run_id=str(run.config.get("mlflow_run_id") or ""),
        per_scenario={
            sid: ScenarioSummary(
                passes=sum(1 for o in outcomes if o[0]),
                runs=len(outcomes),
                mean_score=sum(o[1] for o in outcomes) / len(outcomes),
                tool_failures=sum(o[2] for o in outcomes),
                gating_tool_failures=sum(o[3] for o in outcomes),
                recovered_tool_failures=sum(o[2] - o[3] for o in outcomes),
            )
            for sid, outcomes in per_scenario.items()
        },
    )


def export_keys(summary: EvalRunSummary, location: S3Location) -> tuple[str, str]:
    """Object keys for a run's full record and its summary.

    Returns:
        ``(run_key, summary_key)``.
    """
    partition = (
        f"dataset={sanitize_dataset(summary.dataset)}",
        f"date={summary.run_date.isoformat()}",
        f"{summary.run_id}.json",
    )
    return location.key("runs", *partition), location.key("summaries", *partition)


def export_run_to_s3(
    run: EvalRun,
    uri: str,
    *,
    s3_client: Any = None,
    provenance: Provenance | None = None,
) -> list[str]:
    """Write a run's full record and summary to S3.

    Args:
        run: The completed eval run.
        uri: Destination ``s3://bucket[/prefix]``.
        s3_client: A boto3 S3 client; one is created when omitted.
        provenance: Git/CI metadata to stamp; read from the environment when
            omitted.

    Returns:
        The ``s3://`` URIs written, full record first.
    """
    location = parse_s3_uri(uri)
    client = s3_client or _default_client()
    summary = build_summary(run, provenance=provenance)
    run_key, summary_key = export_keys(summary, location)

    full_record = {
        "summary": summary.model_dump(mode="json"),
        "run": run.model_dump(mode="json"),
    }
    bodies = {
        run_key: json.dumps(full_record, indent=2),
        summary_key: summary.model_dump_json(indent=2),
    }
    for key, body in bodies.items():
        client.put_object(
            Bucket=location.bucket,
            Key=key,
            Body=body.encode("utf-8"),
            ContentType="application/json",
        )
    return [f"s3://{location.bucket}/{key}" for key in bodies]


def load_summaries(
    uri: str,
    dataset: str,
    since: datetime,
    *,
    s3_client: Any = None,
) -> list[EvalRunSummary]:
    """Load a dataset's run summaries from S3, oldest first.

    Args:
        uri: The export root ``s3://bucket[/prefix]``.
        dataset: Dataset name as passed to ``run`` (sanitized for the key).
        since: Skip date partitions before this instant's UTC date.
        s3_client: A boto3 S3 client; one is created when omitted.

    Returns:
        Summaries whose date partition is on or after ``since``, sorted by
        timestamp.
    """
    location = parse_s3_uri(uri)
    client = s3_client or _default_client()
    prefix = location.key("summaries", f"dataset={sanitize_dataset(dataset)}") + "/"
    since_date = since.astimezone(timezone.utc).date()

    summaries: list[EvalRunSummary] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=location.bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            partition_date = _date_partition(key)
            if partition_date is None or partition_date < since_date:
                continue
            body = client.get_object(Bucket=location.bucket, Key=key)["Body"]
            summaries.append(EvalRunSummary.model_validate_json(body.read()))

    return sorted(summaries, key=lambda s: s.run_at)


class RunRecord(BaseModel):
    """A full exported run record (``runs/…`` object): summary plus run."""

    key: str
    summary: EvalRunSummary
    run: EvalRun


def load_run_records(
    uri: str,
    *,
    datasets: list[str] | None = None,
    since: datetime | None = None,
    s3_client: Any = None,
) -> list[RunRecord]:
    """Load full exported run records from ``{uri}/runs/``, oldest first.

    Args:
        uri: The export root ``s3://bucket[/prefix]``.
        datasets: Only these datasets (names as passed to ``run``); all if None.
        since: Skip date partitions before this instant's UTC date; all if None.
            Run records are large, so callers that need only recent history
            should pass it.
        s3_client: A boto3 S3 client; one is created when omitted.

    Returns:
        Every matching record, sorted by run timestamp.
    """
    location = parse_s3_uri(uri)
    client = s3_client or _default_client()
    prefixes = (
        [location.key("runs", f"dataset={sanitize_dataset(d)}") + "/" for d in datasets]
        if datasets
        else [location.key("runs") + "/"]
    )

    records: list[RunRecord] = []
    paginator = client.get_paginator("list_objects_v2")
    for prefix in prefixes:
        for page in paginator.paginate(Bucket=location.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                if not _in_window(obj["Key"], since):
                    continue
                body = client.get_object(Bucket=location.bucket, Key=obj["Key"])
                data = json.loads(body["Body"].read())
                records.append(
                    RunRecord(
                        key=obj["Key"],
                        summary=EvalRunSummary.model_validate(data["summary"]),
                        run=EvalRun.model_validate(data["run"]),
                    )
                )
    return sorted(records, key=lambda r: r.summary.run_at)


def load_run_records_from_dir(
    root: str,
    *,
    datasets: list[str] | None = None,
    since: datetime | None = None,
) -> list[RunRecord]:
    """Load full run records from a local copy of the export (``aws s3 sync``).

    Args:
        root: Directory holding the export's ``runs/`` tree.
        datasets: Only these datasets (names as passed to ``run``); all if None.
        since: Skip date partitions before this instant's UTC date; all if None.

    Returns:
        Every matching record, sorted by run timestamp.
    """
    runs = Path(root) / "runs"
    dirs = (
        [runs / f"dataset={sanitize_dataset(d)}" for d in datasets]
        if datasets
        else [runs]
    )
    records = []
    for directory in dirs:
        for path in sorted(directory.rglob("*.json")):
            if not _in_window(str(path), since):
                continue
            data = json.loads(path.read_text())
            records.append(
                RunRecord(
                    key=str(path.relative_to(root)),
                    summary=EvalRunSummary.model_validate(data["summary"]),
                    run=EvalRun.model_validate(data["run"]),
                )
            )
    return sorted(records, key=lambda r: r.summary.run_at)


def _in_window(key: str, since: datetime | None) -> bool:
    """Whether a key's ``date=`` partition is on or after ``since``'s UTC date."""
    if since is None:
        return True
    partition = _date_partition(key)
    return partition is not None and partition >= since.astimezone(timezone.utc).date()


def _date_partition(key: str) -> date | None:
    """Extract the ``date=YYYY-MM-DD`` partition from an object key."""
    match = re.search(r"/date=(\d{4}-\d{2}-\d{2})/", key)
    if not match:
        return None
    return date.fromisoformat(match.group(1))


def _parse_timestamp(timestamp: str) -> datetime:
    """Parse an ISO-8601 timestamp, treating a naive one as UTC."""
    parsed = datetime.fromisoformat(timestamp)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _default_client() -> Any:
    import boto3

    return boto3.client("s3")

"""Tests for durable S3 export of eval runs and the CLI export wiring."""

import json
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from moto import mock_aws

from packages.tests.eval.harness.cli import _exit_on_export_failures, _export_run
from packages.tests.eval.harness.results.export import (
    SUMMARY_SCHEMA_VERSION,
    EvalRunSummary,
    build_summary,
    export_keys,
    export_run_to_s3,
    load_run_records,
    load_summaries,
    parse_s3_uri,
    sanitize_dataset,
)
from packages.tests.eval.harness.results.models import EvalResult, EvalRun
from packages.tests.eval.harness.token_usage import (
    ROLE_JUDGE,
    ROLE_TARGET_AGENT,
    TokenUsageRollup,
)

BUCKET = "fangorn-test-eval-history"
_CI_VARS = (
    "FANGORN_EVAL_GIT_SHA",
    "FANGORN_EVAL_GIT_BRANCH",
    "FANGORN_EVAL_PIPELINE_ID",
    "CI_COMMIT_SHA",
    "CI_COMMIT_REF_NAME",
    "CI_PIPELINE_ID",
)


@pytest.fixture
def clean_env(monkeypatch):
    for name in _CI_VARS:
        monkeypatch.delenv(name, raising=False)
    yield monkeypatch


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def _result(scenario_id: str, run_index: int, passed: bool, score: float):
    return EvalResult(
        scenario_id=scenario_id,
        model_id="m-id",
        model_name="sonnet-4.6",
        run_index=run_index,
        passed=passed,
        composite_score=score,
        duration_ms=1000,
        usage_rollups=[
            TokenUsageRollup(
                role=ROLE_TARGET_AGENT,
                model_name="sonnet-4.6",
                input_tokens=1000,
                output_tokens=10,
            ),
            TokenUsageRollup(
                role=ROLE_JUDGE,
                model_name="sonnet-4.6",
                input_tokens=200,
                output_tokens=20,
            ),
        ],
    )


def _run(
    dataset: str = "golden",
    timestamp: str = "2026-10-20T02:15:00+00:00",
    run_id: str = "run-1",
) -> EvalRun:
    """Two scenarios x three runs: s1 stable pass, s2 flaky (1/3)."""
    results = [
        _result("s1", 0, True, 4.0),
        _result("s1", 1, True, 5.0),
        _result("s1", 2, True, 3.0),
        _result("s2", 0, True, 3.0),
        _result("s2", 1, False, 2.0),
        _result("s2", 2, False, 1.0),
    ]
    return EvalRun(
        run_id=run_id,
        timestamp=timestamp,
        model_id="m-id",
        model_name="sonnet-4.6",
        dataset=dataset,
        results=results,
        usage_rollups=[r for res in results for r in res.usage_rollups],
        config={
            "mode": "chat",
            "live": True,
            "runs_per_scenario": 3,
            "mlflow_run_id": "mlf-123",
        },
    )


class TestBuildSummary:
    def test_aggregates_repeated_runs(self, clean_env):
        summary = build_summary(_run())

        assert summary.total_results == 6
        assert summary.unique_scenarios == 2
        assert summary.runs_per_scenario == 3
        assert summary.mode == "chat"
        assert summary.flaky_scenario_count == 1
        assert summary.pass_rate == pytest.approx(4 / 6)
        assert summary.per_scenario["s1"].passes == 3
        assert summary.per_scenario["s1"].runs == 3
        assert summary.per_scenario["s1"].mean_score == pytest.approx(4.0)
        assert summary.per_scenario["s2"].passes == 1
        assert summary.per_scenario["s2"].mean_score == pytest.approx(2.0)
        assert summary.mlflow_run_id == "mlf-123"

    def test_splits_execution_and_judge_tokens(self, clean_env):
        summary = build_summary(_run())

        assert summary.total_input_tokens == 6000
        assert summary.total_output_tokens == 60
        assert summary.judge_input_tokens == 1200
        assert summary.judge_output_tokens == 120

    def test_ci_vars_used_when_no_override(self, clean_env):
        clean_env.setenv("CI_COMMIT_SHA", "ci-sha")
        clean_env.setenv("CI_COMMIT_REF_NAME", "mainline")
        clean_env.setenv("CI_PIPELINE_ID", "42")

        summary = build_summary(_run())

        assert (summary.git_sha, summary.git_branch, summary.pipeline_id) == (
            "ci-sha",
            "mainline",
            "42",
        )

    def test_fangorn_eval_vars_take_precedence(self, clean_env):
        clean_env.setenv("CI_COMMIT_SHA", "ci-sha")
        clean_env.setenv("FANGORN_EVAL_GIT_SHA", "job-sha")
        clean_env.setenv("FANGORN_EVAL_GIT_BRANCH", "mainline")
        clean_env.setenv("FANGORN_EVAL_PIPELINE_ID", "7")

        summary = build_summary(_run())

        assert summary.git_sha == "job-sha"
        assert summary.git_branch == "mainline"
        assert summary.pipeline_id == "7"

    def test_missing_metadata_is_empty(self, clean_env):
        summary = build_summary(_run())

        assert summary.git_sha == ""
        assert summary.pipeline_id == ""


class TestS3Keys:
    @pytest.mark.parametrize(
        ("uri", "bucket", "prefix"),
        [
            ("s3://bkt", "bkt", ""),
            ("s3://bkt/", "bkt", ""),
            ("s3://bkt/evals", "bkt", "evals"),
            ("s3://bkt/a/b/", "bkt", "a/b"),
        ],
    )
    def test_parse_uri(self, uri, bucket, prefix):
        location = parse_s3_uri(uri)

        assert (location.bucket, location.prefix) == (bucket, prefix)

    @pytest.mark.parametrize("uri", ["bkt/evals", "s3://", "https://bkt"])
    def test_parse_rejects_non_s3(self, uri):
        with pytest.raises(ValueError):
            parse_s3_uri(uri)

    @pytest.mark.parametrize(
        ("dataset", "expected"),
        [
            ("golden", "golden"),
            ("golden[smoke]", "golden_smoke"),
            ("all[smoke+spatial]", "all_smoke_spatial"),
            ("geospatial_basic", "geospatial_basic"),
        ],
    )
    def test_sanitize_dataset(self, dataset, expected):
        assert sanitize_dataset(dataset) == expected

    def test_key_layout(self, clean_env):
        summary = build_summary(_run(dataset="golden[smoke]"))

        run_key, summary_key = export_keys(summary, parse_s3_uri("s3://bkt/evals"))

        assert run_key == "evals/runs/dataset=golden_smoke/date=2026-10-20/run-1.json"
        assert summary_key == (
            "evals/summaries/dataset=golden_smoke/date=2026-10-20/run-1.json"
        )

    def test_key_layout_without_prefix(self, clean_env):
        summary = build_summary(_run())

        run_key, _ = export_keys(summary, parse_s3_uri("s3://bkt"))

        assert run_key == "runs/dataset=golden/date=2026-10-20/run-1.json"


class TestExportAndLoad:
    def test_export_writes_full_record_and_summary(self, s3, clean_env):
        written = export_run_to_s3(_run(), f"s3://{BUCKET}", s3_client=s3)

        assert written == [
            f"s3://{BUCKET}/runs/dataset=golden/date=2026-10-20/run-1.json",
            f"s3://{BUCKET}/summaries/dataset=golden/date=2026-10-20/run-1.json",
        ]
        full = s3.get_object(
            Bucket=BUCKET, Key="runs/dataset=golden/date=2026-10-20/run-1.json"
        )
        assert full["ContentType"] == "application/json"
        record = json.loads(full["Body"].read())
        assert record["run"]["run_id"] == "run-1"
        assert len(record["run"]["results"]) == 6
        assert record["summary"]["flaky_scenario_count"] == 1

    def test_load_filters_by_date_and_sorts(self, s3, clean_env):
        for run_id, ts in [
            ("old", "2026-09-01T02:00:00+00:00"),
            ("b", "2026-10-17T02:00:00+00:00"),
            ("a", "2026-10-14T02:00:00+00:00"),
        ]:
            export_run_to_s3(
                _run(timestamp=ts, run_id=run_id), f"s3://{BUCKET}", s3_client=s3
            )
        export_run_to_s3(
            _run(dataset="benchmark", run_id="other"), f"s3://{BUCKET}", s3_client=s3
        )

        summaries = load_summaries(
            f"s3://{BUCKET}",
            "golden",
            datetime(2026, 10, 1, tzinfo=timezone.utc),
            s3_client=s3,
        )

        assert [s.run_id for s in summaries] == ["a", "b"]
        assert all(isinstance(s, EvalRunSummary) for s in summaries)

    def test_run_records_filter_by_date(self, s3, clean_env):
        for run_id, ts in [
            ("old", "2026-09-01T02:00:00+00:00"),
            ("new", "2026-10-17T02:00:00+00:00"),
        ]:
            export_run_to_s3(
                _run(timestamp=ts, run_id=run_id), f"s3://{BUCKET}", s3_client=s3
            )

        recent = load_run_records(
            f"s3://{BUCKET}",
            datasets=["golden"],
            since=datetime(2026, 10, 1, tzinfo=timezone.utc),
            s3_client=s3,
        )
        everything = load_run_records(
            f"s3://{BUCKET}", datasets=["golden"], s3_client=s3
        )

        assert [r.run.run_id for r in recent] == ["new"]
        assert [r.run.run_id for r in everything] == ["old", "new"]

    def test_load_empty(self, s3):
        summaries = load_summaries(
            f"s3://{BUCKET}/nothing",
            "golden",
            datetime.now(timezone.utc) - timedelta(days=30),
            s3_client=s3,
        )

        assert summaries == []


class _FailingClient:
    def put_object(self, **_kwargs):
        raise RuntimeError("AccessDenied")


class TestCliExport:
    def test_failure_is_reported_not_raised(self, clean_env, capsys):
        error = _export_run(_run(), f"s3://{BUCKET}", s3_client=_FailingClient())

        assert error is not None
        assert "AccessDenied" in error
        assert "S3 export FAILED" in capsys.readouterr().out

    def test_success_returns_none(self, s3, clean_env, capsys):
        assert _export_run(_run(), f"s3://{BUCKET}", s3_client=s3) is None
        assert "Exported: s3://" in capsys.readouterr().out

    def test_later_runs_still_export_after_a_failure(self, s3, clean_env):
        errors = [
            e
            for e in (
                _export_run(
                    _run(run_id="r1"), f"s3://{BUCKET}", s3_client=_FailingClient()
                ),
                _export_run(_run(run_id="r2"), f"s3://{BUCKET}", s3_client=s3),
            )
            if e
        ]

        assert len(errors) == 1
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
        assert any(k.endswith("/r2.json") for k in keys)

    def test_exit_non_zero_when_any_export_failed(self):
        with pytest.raises(SystemExit) as exc:
            _exit_on_export_failures(["golden: AccessDenied"])

        assert exc.value.code == 1

    def test_no_exit_when_all_exported(self):
        _exit_on_export_failures([])


class TestSummaryV2:
    def test_tool_failures_and_cache_tiers_are_summarized(self, clean_env):
        from packages.tests.eval.harness.results.models import ToolFailure

        failing = _result("geo", 0, True, 4.0)
        failing.tool_failures = [
            ToolFailure(
                tool="roots-geospatial-location_Geocode",
                failure_class="INFRA",
                message="Server roots-geospatial-location not found",
                via="sdk",
            )
        ]
        failing.usage_rollups[0].cache_read_input_tokens = 5000
        failing.usage_rollups[0].cache_write_input_tokens = 300
        run = EvalRun(
            run_id="r1",
            timestamp="2026-10-19T17:42:04+00:00",
            model_id="m-id",
            model_name="sonnet-4.6",
            dataset="golden",
            results=[
                failing,
                _result("geo", 1, True, 5.0),
                _result("wx", 0, True, 5.0),
            ],
        )

        summary = build_summary(run)

        assert summary.schema_version == SUMMARY_SCHEMA_VERSION == 4
        assert summary.runs_with_tool_failures == 1
        assert summary.tool_failure_count == 1
        assert summary.tool_failures_by_tool == {"roots-geospatial-location_Geocode": 1}
        assert summary.per_scenario["geo"].tool_failures == 1
        assert summary.per_scenario["wx"].tool_failures == 0
        assert summary.total_cache_read_input_tokens == 5000
        assert summary.total_cache_write_input_tokens == 300
        assert summary.judge_cache_read_input_tokens == 0

    def test_v1_summary_still_loads(self):
        v1 = {
            "schema_version": 1,
            "run_id": "old",
            "timestamp": "2026-10-01T00:00:00+00:00",
            "dataset": "golden",
            "model_name": "sonnet-4.6",
            "model_id": "m-id",
            "total_results": 2,
            "unique_scenarios": 2,
            "pass_rate": 1.0,
            "mean_score": 4.5,
            "flaky_scenario_count": 0,
            "total_input_tokens": 950,
            "total_output_tokens": 2100,
            "total_cost_usd": 0.03,
            "total_duration_ms": 100,
            "per_scenario": {"a": {"passes": 1, "runs": 1, "mean_score": 4.0}},
        }

        summary = EvalRunSummary.model_validate(v1)

        assert summary.schema_version == 1
        assert summary.runs_with_tool_failures == 0
        assert summary.tool_failures_by_tool == {}
        assert summary.total_cache_read_input_tokens == 0
        assert summary.per_scenario["a"].tool_failures == 0


class TestCacheAwareCost:
    def test_cost_prices_cache_tiers(self):
        # The observed smoke execution on sonnet-4.6 ($3 in / $15 out per MTok;
        # cache read 0.1x, cache write 1.25x of input):
        #   348 * 3e-6 + 837 * 15e-6 + 81337 * 0.3e-6 + 2248 * 3.75e-6
        #   = 0.001044 + 0.012555 + 0.0244011 + 0.00843 = 0.0464301
        result = EvalResult(
            scenario_id="s",
            model_id="m-id",
            model_name="sonnet-4.6",
            usage_rollups=[
                TokenUsageRollup(
                    role=ROLE_TARGET_AGENT,
                    model_name="sonnet-4.6",
                    input_tokens=348,
                    output_tokens=837,
                    cache_read_input_tokens=81337,
                    cache_write_input_tokens=2248,
                ),
                # Judge usage is excluded from cost.
                TokenUsageRollup(
                    role=ROLE_JUDGE,
                    model_name="sonnet-4.6",
                    input_tokens=10_000,
                    cache_read_input_tokens=10_000,
                ),
            ],
        )

        assert result.cost_usd == pytest.approx(0.0464301)

    def test_opus_pricing_is_current(self):
        from packages.tests.eval.harness.config import get_pricing

        pricing = get_pricing("opus-4.6")

        assert pricing["input"] == pytest.approx(0.005)
        assert pricing["output"] == pytest.approx(0.025)
        assert pricing["cache_read"] == pytest.approx(0.0005)
        assert pricing["cache_write"] == pytest.approx(0.00625)


class TestSummaryV3:
    def test_gating_and_recovered_failures_are_split(self, clean_env):
        from packages.tests.eval.harness.results.models import ToolFailure

        infra = _result("geo", 0, True, 4.0)
        infra.tool_failures = [
            ToolFailure(
                tool="roots-geospatial-location_Geocode",
                failure_class="INFRA",
                message="Server roots-geospatial-location not found",
                via="sdk",
            )
        ]
        misuse = _result("geo", 1, True, 5.0)
        misuse.tool_failures = [
            ToolFailure(
                tool="roots-geospatial-location_Geocode",
                failure_class="TOOL",
                message="validation error",
                via="sdk",
                recovered=True,
            )
        ]
        run = EvalRun(
            run_id="r1",
            timestamp="2026-10-19T17:42:04+00:00",
            model_id="m-id",
            model_name="sonnet-4.6",
            dataset="golden",
            results=[infra, misuse, _result("wx", 0, True, 5.0)],
        )

        summary = build_summary(run)

        assert summary.runs_with_tool_failures == 2
        assert summary.gating_tool_failure_runs == 1
        assert summary.gating_tool_failures_by_tool == {
            "roots-geospatial-location_Geocode": 1
        }
        assert summary.recovered_tool_failure_count == 1
        assert summary.recovered_tool_failures_by_tool == {
            "roots-geospatial-location_Geocode": 1
        }
        assert summary.per_scenario["geo"].gating_tool_failures == 1
        assert summary.per_scenario["geo"].recovered_tool_failures == 1

    def test_v2_summary_treats_all_failures_as_gating(self):
        v2 = {
            "schema_version": 2,
            "run_id": "old",
            "timestamp": "2026-10-01T00:00:00+00:00",
            "dataset": "golden",
            "model_name": "sonnet-4.6",
            "model_id": "m-id",
            "total_results": 2,
            "unique_scenarios": 1,
            "pass_rate": 1.0,
            "mean_score": 4.5,
            "flaky_scenario_count": 0,
            "total_input_tokens": 950,
            "total_output_tokens": 2100,
            "runs_with_tool_failures": 1,
            "tool_failure_count": 2,
            "tool_failures_by_tool": {"roots-geospatial-location_Geocode": 2},
            "total_cost_usd": 0.03,
            "total_duration_ms": 100,
            "per_scenario": {
                "a": {"passes": 2, "runs": 2, "mean_score": 4.5, "tool_failures": 2}
            },
        }

        summary = EvalRunSummary.model_validate(v2)

        assert summary.gating_tool_failure_runs == 1
        assert summary.gating_tool_failures_by_tool == {
            "roots-geospatial-location_Geocode": 2
        }
        assert summary.recovered_tool_failure_count == 0
        assert summary.per_scenario["a"].gating_tool_failures == 2

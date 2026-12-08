"""Tests for the drill-down trend report builder and its HTML renderer."""

import json
from datetime import datetime, timezone

import pytest

from packages.tests.eval.harness.results.export import (
    Provenance,
    RunRecord,
    build_summary,
    load_run_records_from_dir,
)
from packages.tests.eval.harness.results.models import (
    UNKNOWN_TOOL_KEY,
    EvalResult,
    EvalRun,
    JudgeScore,
    ToolFailure,
)
from packages.tests.eval.harness.results.report import (
    FAILURE_NEW,
    FAILURE_PERSISTENT,
    FAILURE_RESOLVED,
    STATUS_ALWAYS_FAILING,
    STATUS_FLAKY,
    STATUS_GONE,
    STATUS_NEW,
    STATUS_RECOVERED,
    STATUS_REGRESSED,
    STATUS_STABLE,
    build_report,
    is_broken_tool_pass,
    normalize_message,
)
from packages.tests.eval.harness.results.report_html import render_html

GEOCODE_DOWN = ToolFailure(
    tool="roots-geospatial-location_Geocode",
    failure_class="INFRA",
    message="Server roots-geospatial-location not found",
)


@pytest.fixture
def clean_env(monkeypatch):
    for var in (
        "FANGORN_EVAL_GIT_SHA",
        "FANGORN_EVAL_GIT_BRANCH",
        "FANGORN_EVAL_PIPELINE_ID",
        "CI_COMMIT_SHA",
        "CI_COMMIT_REF_NAME",
        "CI_PIPELINE_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    yield


def _result(
    scenario_id: str,
    run_index: int,
    passed: bool,
    *,
    score: float = 4.0,
    failures: list[ToolFailure] | None = None,
    reasoning: str = "fine",
    duration_ms: int = 1000,
) -> EvalResult:
    return EvalResult(
        scenario_id=scenario_id,
        model_id="m-id",
        model_name="sonnet-4.6",
        run_index=run_index,
        passed=passed,
        composite_score=score,
        duration_ms=duration_ms,
        tool_failures=failures or [],
        scores=[
            JudgeScore(
                judge_name="llm_judge",
                dimensions={"correctness": score, "efficiency": score - 1},
                overall=score,
                reasoning=reasoning,
                passed=passed,
            )
        ],
    )


def _record(
    day: int,
    results: list[EvalResult],
    *,
    dataset: str = "golden",
    model_name: str = "sonnet-4.6",
) -> RunRecord:
    run = EvalRun(
        run_id=f"{dataset}-{model_name}-{day}",
        timestamp=f"2026-10-{day:02d}T08:00:00+00:00",
        model_id="m-id",
        model_name=model_name,
        dataset=dataset,
        results=results,
    )
    summary = build_summary(
        run, provenance=Provenance(git_sha=f"{day:02d}abcdef0123", pipeline_id="1")
    )
    return RunRecord(key=f"runs/{run.run_id}.json", summary=summary, run=run)


def _passes(scenario_id: str, passed: int, runs: int = 3, **kwargs) -> list:
    return [_result(scenario_id, i, i < passed, **kwargs) for i in range(runs)]


class TestScenarioStatus:
    def test_classifies_each_change(self, clean_env):
        sweeps = [
            _passes("stable", 3)
            + _passes("regress", 3)
            + _passes("recover", 0)
            + _passes("chronic", 1)
            + _passes("flaky", 3)
            + _passes("gone", 3),
            _passes("stable", 3)
            + _passes("regress", 3)
            + _passes("recover", 1)
            + _passes("chronic", 1)
            + _passes("flaky", 2)
            + _passes("gone", 3),
            _passes("stable", 3)
            + _passes("regress", 2)
            + _passes("recover", 3)
            + _passes("chronic", 1)
            + _passes("flaky", 2)
            + _passes("new", 3),
        ]
        records = [_record(20 + i, results) for i, results in enumerate(sweeps)]

        report = build_report(records)

        status = {r.scenario_id: r.status for r in report.datasets[0].scenarios}
        assert status == {
            "stable": STATUS_STABLE,
            "regress": STATUS_REGRESSED,
            "recover": STATUS_RECOVERED,
            "chronic": STATUS_ALWAYS_FAILING,
            "flaky": STATUS_FLAKY,
            "gone": STATUS_GONE,
            "new": STATUS_NEW,
        }

    def test_needs_attention_sorts_first(self, clean_env):
        records = [
            _record(20, _passes("a_stable", 3) + _passes("z_regress", 3)),
            _record(21, _passes("a_stable", 3) + _passes("z_regress", 1)),
        ]

        rows = build_report(records).datasets[0].scenarios

        assert [r.scenario_id for r in rows] == ["z_regress", "a_stable"]

    def test_cells_carry_latest_reasoning(self, clean_env):
        records = [_record(20, _passes("s", 1, reasoning="looked up from memory"))]

        cell = build_report(records).datasets[0].scenarios[0].cells[-1]

        assert cell.passes == 1
        assert cell.runs == 3
        assert cell.reasoning == ["looked up from memory"] * 3


class TestBrokenToolPasses:
    def test_counts_pass_with_unrecovered_platform_failure(self):
        assert is_broken_tool_pass(_result("s", 0, True, failures=[GEOCODE_DOWN]))

    @pytest.mark.parametrize(
        "result",
        [
            _result("s", 0, False, failures=[GEOCODE_DOWN]),
            _result(
                "s",
                0,
                True,
                failures=[GEOCODE_DOWN.model_copy(update={"recovered": True})],
            ),
            _result(
                "s",
                0,
                True,
                failures=[GEOCODE_DOWN.model_copy(update={"failure_class": "TOOL"})],
            ),
            _result("s", 0, True),
        ],
        ids=["failed", "recovered", "agent-misuse", "no-failure"],
    )
    def test_ignores_everything_else(self, result):
        assert not is_broken_tool_pass(result)

    def test_listed_for_latest_sweep(self, clean_env):
        records = [
            _record(20, [_result("geo", 0, True, failures=[GEOCODE_DOWN])]),
            _record(
                21,
                [
                    _result(
                        "geo", 0, True, failures=[GEOCODE_DOWN], reasoning="memory"
                    ),
                    _result("geo", 1, False, failures=[GEOCODE_DOWN]),
                ],
            ),
        ]

        section = build_report(records).datasets[0]

        assert [s.broken_tool_passes for s in section.sweeps] == [1, 1]
        assert [(p.scenario_id, p.run_index) for p in section.broken_tool_passes] == [
            ("geo", 0)
        ]
        assert section.broken_tool_passes[0].tools == [
            "roots-geospatial-location_Geocode"
        ]
        assert section.broken_tool_passes[0].reasoning == "memory"


class TestFailureRows:
    def test_normalizes_ids_so_one_failure_groups(self, clean_env):
        def no_storage(ds: str) -> ToolFailure:
            return ToolFailure(
                tool="roots-platform-analytics_RunSQLQuery",
                failure_class="TOOL",
                message=f"Dataset '{ds}' exists in workspace 'ws-1e0e99561e42' but "
                "has no storage location",
                recovered=True,
            )

        records = [
            _record(
                20,
                [
                    _result("a", 0, True, failures=[no_storage("cedar-fcc823cd3cbc")]),
                    _result("b", 0, True, failures=[no_storage("cedar-386d5fba8832")]),
                ],
            )
        ]

        rows = build_report(records).datasets[0].failures

        assert len(rows) == 1
        assert rows[0].counts == [2]
        assert rows[0].latest_recovered == 2
        assert rows[0].scenarios == ["a", "b"]
        assert "cedar-<id>" in rows[0].message
        assert "ws-<id>" in rows[0].message

    def test_invented_tools_share_one_row_with_examples(self, clean_env):
        def invented(name: str) -> ToolFailure:
            return ToolFailure(
                tool=name,
                failure_class="TOOL",
                message=f"Server {name.split('_')[0]} not found",
                unknown_tool=True,
            )

        records = [
            _record(
                20,
                [
                    _result(
                        "doc",
                        0,
                        False,
                        failures=[invented("blob_Read"), invented("extract_document")],
                    ),
                    _result("doc", 1, False, failures=[invented("blob_Read")]),
                ],
            )
        ]

        rows = build_report(records).datasets[0].failures

        assert len(rows) == 1
        assert rows[0].tool == UNKNOWN_TOOL_KEY
        assert rows[0].counts == [3]
        assert rows[0].examples == ["blob_Read", "extract_document"]

    def test_status_new_persistent_resolved(self, clean_env):
        old = ToolFailure(tool="old_Tool", failure_class="CODE", message="boom")
        records = [
            _record(20, [_result("s", 0, False, failures=[old, GEOCODE_DOWN])]),
            _record(21, [_result("s", 0, False, failures=[GEOCODE_DOWN])]),
            _record(
                22,
                [
                    _result(
                        "s",
                        0,
                        False,
                        failures=[
                            GEOCODE_DOWN,
                            ToolFailure(tool="new_Tool", failure_class="INFRA"),
                        ],
                    )
                ],
            ),
        ]

        rows = {f.tool: f for f in build_report(records).datasets[0].failures}

        assert rows["roots-geospatial-location_Geocode"].status == FAILURE_PERSISTENT
        assert rows["roots-geospatial-location_Geocode"].counts == [1, 1, 1]
        assert rows["new_Tool"].status == FAILURE_NEW
        assert rows["old_Tool"].status == FAILURE_RESOLVED
        assert list(rows)[-1] == "old_Tool"

    def test_unwraps_content_block(self):
        assert normalize_message("{'text': 'Error executing tool X'}").startswith(
            "Error executing tool X"
        )


class TestBuildReport:
    def test_uses_only_newest_model_and_max_sweeps(self, clean_env):
        records = [
            _record(18, _passes("s", 3), model_name="opus-4.5"),
            _record(19, _passes("s", 3)),
            _record(20, _passes("s", 3)),
            _record(21, _passes("s", 3)),
        ]

        section = build_report(records, max_sweeps=2).datasets[0]

        assert section.model_name == "sonnet-4.6"
        assert [s.timestamp[:10] for s in section.sweeps] == [
            "2026-10-20",
            "2026-10-21",
        ]

    def test_datasets_in_requested_order_and_skips_missing(self, clean_env):
        records = [
            _record(20, _passes("s", 3), dataset="golden"),
            _record(20, _passes("s", 3), dataset="benchmark"),
        ]

        report = build_report(records, datasets=["benchmark", "nope", "golden"])

        assert [d.dataset for d in report.datasets] == ["benchmark", "golden"]

    def test_sweep_point_dimensions_and_durations(self, clean_env):
        results = [
            _result("s", 0, True, score=4.0, duration_ms=10_000),
            _result("s", 1, True, score=2.0, duration_ms=90_000),
        ]

        point = build_report([_record(20, results)]).datasets[0].sweeps[0]

        assert point.dimensions == {"correctness": 3.0, "efficiency": 2.0}
        assert point.p95_duration_s == 90.0
        assert point.label == "10-20 20abcde"


class TestRenderHtml:
    def test_escapes_untrusted_run_text(self, clean_env):
        hostile = "<script>alert(1)</script>"
        records = [
            _record(20, _passes("s", 3)),
            _record(
                21,
                _passes("s", 1, reasoning=hostile)
                + [
                    _result(
                        "t",
                        0,
                        True,
                        failures=[
                            ToolFailure(
                                tool="x_Y", failure_class="INFRA", message=hostile
                            )
                        ],
                    )
                ],
            ),
        ]

        page = render_html(build_report(records, generated_at="now"))

        assert hostile not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
        assert page.count("<script>") == 1

    def test_renders_empty_report(self):
        page = render_html(build_report([]))

        assert "No exported runs found." in page


class TestLoadRunRecordsFromDir:
    def test_reads_exported_layout(self, clean_env, tmp_path):
        record = _record(20, _passes("s", 3))
        path = tmp_path / "runs" / "dataset=golden" / "date=2026-10-20" / "r.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({
                "summary": record.summary.model_dump(mode="json"),
                "run": record.run.model_dump(mode="json"),
            })
        )

        loaded = load_run_records_from_dir(str(tmp_path), datasets=["golden"])

        assert len(loaded) == 1
        assert loaded[0].run.results[0].scenario_id == "s"
        assert loaded[0].key == "runs/dataset=golden/date=2026-10-20/r.json"
        assert load_run_records_from_dir(str(tmp_path), datasets=["other"]) == []

    def test_since_skips_older_partitions(self, clean_env, tmp_path):
        for day in (5, 20):
            record = _record(day, _passes("s", 3))
            path = tmp_path / "runs" / "dataset=golden" / f"date=2026-10-{day:02d}"
            path.mkdir(parents=True)
            (path / "r.json").write_text(
                json.dumps({
                    "summary": record.summary.model_dump(mode="json"),
                    "run": record.run.model_dump(mode="json"),
                })
            )

        loaded = load_run_records_from_dir(
            str(tmp_path), since=datetime(2026, 10, 10, tzinfo=timezone.utc)
        )

        assert [r.run.timestamp[:10] for r in loaded] == ["2026-10-20"]

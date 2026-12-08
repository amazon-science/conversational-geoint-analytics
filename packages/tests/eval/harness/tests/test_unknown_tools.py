"""Tests for telling invented tool/server names from real outages."""

import asyncio
from datetime import datetime, timezone

import boto3
import httpx
import pytest
from moto import mock_aws

from packages.tests.eval.harness.diagnostics import (
    INFRA,
    TOOL,
    collect_tool_failures,
    format_tool_failures,
    is_real_server,
)
from packages.tests.eval.harness.results.export import (
    EvalRunSummary,
    build_summary,
    export_run_to_s3,
    load_summaries,
)
from packages.tests.eval.harness.results.models import (
    UNKNOWN_TOOL_KEY,
    EvalResult,
    EvalRun,
    ToolFailure,
)
from packages.tests.eval.harness.results.reclassify import (
    reclassify_export,
    reclassify_run,
)
from packages.tests.eval.harness.server_registry import fetch_registered_servers

BUCKET = "eval-history"
SINCE = datetime(2026, 10, 19, tzinfo=timezone.utc)
REGISTRY = frozenset({
    "roots-platform-analytics",
    "roots-geospatial-esri-1",
    "fangorn-docs",
})


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def _cell(*lines: str) -> dict:
    """An execute_python cell whose stdout carries SDK failure wrappers."""
    body = "\n".join(lines)
    return {
        "name": "execute_python",
        "output": f"Traceback (most recent call last):\n{body}\n",
        "status": "",
    }


def _only_failure(tool_calls: list[dict], **kwargs) -> ToolFailure:
    failures = collect_tool_failures(tool_calls, **kwargs)
    assert len(failures) == 1
    return failures[0]


def _result(scenario_id: str, tool_calls: list[dict], **kwargs) -> EvalResult:
    return EvalResult(
        scenario_id=scenario_id,
        model_id="m-id",
        model_name="sonnet-4.6",
        run_index=0,
        passed=False,
        composite_score=0.0,
        duration_ms=1000,
        tool_calls=tool_calls,
        **kwargs,
    )


class TestObservedInventedNames:
    """Each case is a failure seen in the 2026-10-19 local sweep."""

    @pytest.mark.parametrize(
        ("tool", "server"),
        [
            ("esri_server_1_QueryFeatureService", "esri"),
            ("document_parse", "document"),
            ("core_ReadDocument", "core"),
            ("roots_openapi_list_operations", "roots"),
        ],
    )
    def test_server_not_found_for_invented_name_is_unknown_tool(self, tool, server):
        failure = _only_failure([
            _cell(f"RuntimeError: SDK tool failed ({tool}): Server {server} not found")
        ])

        assert failure.failure_class == TOOL
        assert failure.unknown_tool is True
        assert failure.tool == tool
        assert failure.is_gating  # never recovered

    def test_invalid_tool_name_is_unknown_tool(self):
        failure = _only_failure([
            _cell(
                "RuntimeError: SDK tool error (ReadDocument): "
                "Invalid tool name: ReadDocument"
            )
        ])

        assert failure.failure_class == TOOL
        assert failure.unknown_tool is True

    def test_disabled_real_server_stays_infra(self):
        """roots-geospatial-location disabled in components.yaml is an outage, not misuse."""
        line = (
            "RuntimeError: SDK tool failed (roots-geospatial-location_Geocode): "
            "Server roots-geospatial-location not found"
        )

        for known in (None, REGISTRY):  # unregistered, but real-shaped
            failure = _only_failure([_cell(line)], known_servers=known)
            assert failure.failure_class == INFRA
            assert failure.unknown_tool is False

    def test_direct_record_invented_server_is_unknown_tool(self):
        failure = _only_failure([
            {
                "name": "roots_geospatial_esri_1",
                "output": "Error: Server esri not found",
            }
        ])

        assert failure.failure_class == TOOL
        assert failure.unknown_tool is True


class TestRealServerDetection:
    def test_registry_makes_nonstandard_name_real(self):
        line = "RuntimeError: SDK tool failed (fangorn-docs_Read): Server fangorn-docs not found"

        with_registry = _only_failure([_cell(line)], known_servers=REGISTRY)
        without = _only_failure([_cell(line)])

        assert with_registry.failure_class == INFRA
        assert without.failure_class == TOOL and without.unknown_tool

    def test_server_reached_earlier_in_the_result_is_real(self):
        calls = [
            {"name": "customsrv_Foo", "output": '{"rows": 3}'},
            _cell(
                "RuntimeError: SDK tool failed (customsrv_Bar): Server customsrv not found"
            ),
        ]

        failure = _only_failure(calls)

        assert failure.failure_class == INFRA

    @pytest.mark.parametrize(
        ("name", "real"),
        [
            ("roots-geospatial-location", True),
            ("roots-geospatial-esri-1", True),
            ("roots-geospatial-ogc-noaa", True),
            ("xylem-workspace", True),
            ("entmoot-local", True),
            ("esri", False),
            ("roots", False),
            ("document", False),
            ("roots_geospatial_esri_1", False),
        ],
    )
    def test_name_shape_fallback(self, name, real):
        assert is_real_server(name) is real

    def test_registry_lookup_is_case_insensitive(self):
        assert is_real_server("Fangorn-Docs", known_servers=REGISTRY)

    def test_console_line_tags_unknown_tool(self):
        failure = ToolFailure(
            tool="pdf_extract", failure_class=TOOL, message="x", unknown_tool=True
        )

        assert "(TOOL, unknown tool)" in format_tool_failures([failure])[0]


def _run_with_failures() -> EvalRun:
    unknown = [
        ToolFailure(tool=name, failure_class=TOOL, unknown_tool=True)
        for name in ("pdf_extract", "read_document", "pdf_extract")
    ]
    real = ToolFailure(tool="roots-geospatial-location_Geocode", failure_class=INFRA)
    return EvalRun(
        run_id="r1",
        timestamp="2026-10-19T21:00:00+00:00",
        model_id="m-id",
        model_name="sonnet-4.6",
        dataset="golden",
        results=[
            _result("a", [], tool_failures=unknown[:2]),
            _result("b", [], tool_failures=[unknown[2], real]),
        ],
    )


class TestBucketing:
    def test_unknown_tools_share_one_bucket(self):
        run = _run_with_failures()

        assert run.tool_failures_by_tool == {
            UNKNOWN_TOOL_KEY: 3,
            "roots-geospatial-location_Geocode": 1,
        }
        assert run.gating_tool_failures_by_tool[UNKNOWN_TOOL_KEY] == 3
        assert run.unknown_tool_names == 2

    def test_summary_carries_bucket_and_distinct_count(self):
        summary = build_summary(_run_with_failures())

        assert summary.schema_version == 4
        assert summary.tool_failures_by_tool[UNKNOWN_TOOL_KEY] == 3
        assert summary.unknown_tool_names == 2

    def test_v3_summary_still_loads(self):
        data = build_summary(_run_with_failures()).model_dump()
        data["schema_version"] = 3
        del data["unknown_tool_names"]

        loaded = EvalRunSummary.model_validate(data)

        assert loaded.unknown_tool_names == 0
        assert loaded.gating_tool_failure_runs == 2


def _registry_transport(pages: list[dict], seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        cursor = request.url.params.get("cursor")
        return httpx.Response(200, json=pages[int(cursor) if cursor else 0])

    return httpx.MockTransport(handler)


class _Config:
    xylem_url = ""
    gateway_url = "http://gw"
    workspace_id = "ws-1"


class TestRegistryFetch:
    def test_paginates_and_sends_workspace(self):
        pages = [
            {
                "items": [{"id": "roots-geospatial-stac", "name": "STAC"}],
                "has_more": True,
                "next_cursor": "1",
            },
            {
                "items": [{"id": "fangorn-docs", "name": "Docs"}],
                "has_more": False,
                "next_cursor": None,
            },
        ]
        seen: list[httpx.Request] = []

        async def go():
            async with httpx.AsyncClient(
                transport=_registry_transport(pages, seen)
            ) as client:
                return await fetch_registered_servers(_Config(), "tok", client=client)

        names = asyncio.run(go())

        assert names == {"roots-geospatial-stac", "STAC", "fangorn-docs", "Docs"}
        assert seen[0].url.path == "/xylem/api/v1/gateway/servers"
        assert seen[0].headers["X-Fangorn-Workspace"] == "ws-1"
        assert seen[0].headers["Authorization"] == "Bearer tok"

    def test_failure_returns_none(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(403))

        async def go():
            async with httpx.AsyncClient(transport=transport) as client:
                return await fetch_registered_servers(_Config(), "tok", client=client)

        assert asyncio.run(go()) is None


def _misclassified_run() -> EvalRun:
    """A run exported by the old classifier: an invented name stored as INFRA."""
    line = "RuntimeError: SDK tool failed (document_parse): Server document not found"
    return EvalRun(
        run_id="r-old",
        timestamp="2026-10-19T21:30:00+00:00",
        model_id="m-id",
        model_name="sonnet-4.6",
        dataset="golden",
        config={"mode": "chat", "runs_per_scenario": 1},
        results=[
            _result(
                "documents_analyze",
                [_cell(line)],
                tool_failures=[
                    ToolFailure(
                        tool="document_parse",
                        failure_class=INFRA,
                        message="Server document not found",
                        via="sdk",
                    )
                ],
            )
        ],
    )


class TestReclassify:
    def test_reclassify_run_recomputes_tool_failures(self):
        updated = reclassify_run(_misclassified_run())

        (failure,) = updated.results[0].tool_failures
        assert failure.failure_class == TOOL and failure.unknown_tool
        assert updated.results[0].passed is False  # outcome kept as recorded

    def test_round_trip_keeps_source_and_provenance(self, s3, monkeypatch):
        monkeypatch.setenv("FANGORN_EVAL_GIT_SHA", "abc123")
        src = f"s3://{BUCKET}/sweep"
        export_run_to_s3(_misclassified_run(), src, s3_client=s3)
        monkeypatch.setenv("FANGORN_EVAL_GIT_SHA", "different")
        before = {
            o["Key"]: s3.get_object(Bucket=BUCKET, Key=o["Key"])["Body"].read()
            for o in s3.list_objects_v2(Bucket=BUCKET)["Contents"]
        }

        pairs = reclassify_export(src, f"s3://{BUCKET}/sweep-v4", s3_client=s3)

        assert len(pairs) == 1
        for key, body in before.items():
            assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == body
        (summary,) = load_summaries(
            f"s3://{BUCKET}/sweep-v4", "golden", SINCE, s3_client=s3
        )
        assert summary.git_sha == "abc123"
        assert summary.tool_failures_by_tool == {UNKNOWN_TOOL_KEY: 1}
        assert summary.unknown_tool_names == 1

    def test_refuses_to_overwrite_source(self, s3):
        with pytest.raises(ValueError):
            reclassify_export(f"s3://{BUCKET}/a", f"s3://{BUCKET}/a/", s3_client=s3)

    def test_dataset_filter_skips_other_datasets(self, s3):
        src = f"s3://{BUCKET}/sweep"
        export_run_to_s3(_misclassified_run(), src, s3_client=s3)

        pairs = reclassify_export(
            src, f"s3://{BUCKET}/out", datasets=["benchmark"], s3_client=s3
        )

        assert pairs == []

    def test_registry_recorded_on_run_is_used(self):
        line = "RuntimeError: SDK tool failed (docsvc_Parse): Server docsvc not found"
        run = EvalRun(
            run_id="r",
            timestamp="2026-10-19T21:30:00+00:00",
            model_id="m-id",
            model_name="sonnet-4.6",
            dataset="golden",
            config={"registered_servers": ["docsvc"]},
            results=[_result("s", [_cell(line)])],
        )

        (failure,) = reclassify_run(run).results[0].tool_failures

        assert failure.failure_class == INFRA and not failure.unknown_tool


class TestRegistryEdges:
    def test_disabled_shaped_server_absent_from_registry_stays_infra(self):
        line = (
            "RuntimeError: SDK tool failed (roots-geospatial-location_Geocode): "
            "Server roots-geospatial-location not found"
        )

        failure = _only_failure([_cell(line)], known_servers=REGISTRY)

        assert failure.failure_class == INFRA

    def test_direct_xylem_url_wins_over_gateway(self):
        from packages.tests.eval.harness.server_registry import xylem_base_url

        class Direct(_Config):
            xylem_url = "http://fangorn-xylem:8000/"

        assert xylem_base_url(Direct()) == "http://fangorn-xylem:8000"
        assert xylem_base_url(_Config()) == "http://gw/xylem"


class TestComponentCatalog:
    """The catalog (components.yaml) decides which roots-* names are real."""

    @pytest.mark.parametrize(
        "server",
        ["roots-pdf", "roots-documents", "roots-ocr", "roots-uploads", "roots-blob"],
    )
    def test_invented_roots_names_seen_in_sweep_are_unknown(self, server):
        line = (
            f"RuntimeError: SDK tool failed ({server}_Read): Server {server} not found"
        )

        failure = _only_failure([_cell(line)])

        assert failure.failure_class == TOOL and failure.unknown_tool

    def test_defined_but_unregistered_server_is_real(self):
        assert is_real_server(
            "roots-geospatial-location", known_servers={"roots-platform-analytics"}
        )

    def test_without_catalog_falls_back_to_name_shape(self, monkeypatch, tmp_path):
        from packages.tests.eval.harness import diagnostics

        monkeypatch.setattr(diagnostics, "_COMPONENT_CATALOG", tmp_path / "missing")
        diagnostics.platform_servers.cache_clear()
        try:
            assert diagnostics.platform_servers() is None
            assert is_real_server("roots-pdf")  # looser shape stands in
            assert not is_real_server("document")
        finally:
            diagnostics.platform_servers.cache_clear()


class TestHttp503Marker:
    def test_503_inside_a_dataset_id_is_not_an_outage(self):
        calls = [
            {
                "name": "roots-platform-analytics_RunSQLQuery",
                "output": "{'id': 'cedar-e2df92f0503f', 'title': 'SQL Query Result'}",
                "status": "",
            }
        ]

        assert collect_tool_failures(calls) == []

    def test_bare_503_is_infra(self):
        calls = [
            {
                "name": "roots-platform-analytics_RunSQLQuery",
                "output": "upstream returned 503",
                "status": "",
            }
        ]

        assert _only_failure(calls).failure_class == INFRA


class TestInventedToolsOnRealServers:
    def test_tool_missing_from_real_server_is_unknown(self):
        line = (
            "RuntimeError: SDK tool error (roots-platform-artifacts_ExtractText): "
            "Tool ExtractText not found on server roots-platform-artifacts"
        )

        failure = _only_failure([_cell(line)])

        assert failure.failure_class == TOOL and failure.unknown_tool

    def test_url_used_as_tool_name_is_unknown(self):
        url = "https://services1.arcgis.com/x/arcgis/rest/services/Fire/FeatureServer/0"
        line = f"RuntimeError: SDK tool error ({url}): Not Found"

        failure = _only_failure([_cell(line)])

        assert failure.unknown_tool and failure.failure_class == TOOL

    def test_unreachable_real_server_is_infra(self):
        line = (
            "RuntimeError: SDK tool error (roots-geospatial-ogc-noaa_hazards): Server "
            "unreachable: roots-geospatial-ogc-noaa - unhandled errors in a TaskGroup"
        )

        failure = _only_failure([_cell(line)])

        assert failure.failure_class == INFRA and not failure.unknown_tool

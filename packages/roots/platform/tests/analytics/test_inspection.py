"""Tests for the InspectionService.

These tests verify dataset inspection functionality using real DuckDB
against local Parquet fixtures (no S3 required).
"""

import json
from datetime import date, datetime

import pandas as pd
import pytest

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.roots.platform.analytics.config import AnalyticsWorkerConfig
from fangorn.roots.platform.analytics.models.inspection import (
    ColumnStat,
    PreviewResult,
    SummaryResult,
)
from fangorn.roots.platform.analytics.services.inspection import InspectionService

WS = "ws-0123456789ab"


@pytest.fixture
async def pool():
    """Create a DuckDB pool for testing."""
    pool = AsyncDuckDBPool(
        memory_limit_gb=1,
        pool_size=1,
        thread_limit=1,
    )
    yield pool
    await pool.shutdown()


@pytest.fixture
def service(pool):
    """An InspectionService at the thresholds the config declares.

    Read from the config fields rather than restated, so the fixture cannot be
    sized against a gate production does not use.
    """
    return InspectionService(
        pool=pool,
        top_values_max_distinct=AnalyticsWorkerConfig.model_fields[
            "summarize_top_values_max_distinct"
        ].default,
        top_values_limit=AnalyticsWorkerConfig.model_fields[
            "summarize_top_values_limit"
        ].default,
    )


@pytest.fixture
def sample_parquet(tmp_path):
    """Create a sample Parquet file with mixed types."""
    df = pd.DataFrame({
        "name": ["Alice", "Bob", "Charlie", "Diana", "Eve"],
        "age": [30, 25, 35, 28, 32],
        "score": [95.5, 87.3, 92.1, 88.7, 91.0],
        "city": ["NYC", "LA", "NYC", "Chicago", "LA"],
    })
    path = tmp_path / "sample.parquet"
    df.to_parquet(path, index=False)
    return str(path)


@pytest.fixture
def parquet_with_nulls(tmp_path):
    """Create a Parquet file with intentional nulls."""
    df = pd.DataFrame({
        "id": [1, 2, 3, 4, 5],
        "value": [10.0, None, 30.0, None, 50.0],
        "label": ["a", "b", None, "d", None],
    })
    path = tmp_path / "nulls.parquet"
    df.to_parquet(path, index=False)
    return str(path)


@pytest.fixture
def temporal_parquet(tmp_path):
    """Create a Parquet file with temporal columns."""
    df = pd.DataFrame({
        "event": ["start", "middle", "end"],
        "event_date": [date(2024, 1, 1), date(2024, 6, 15), date(2024, 12, 31)],
        "created_at": [
            datetime(2024, 1, 1, 8, 0),
            datetime(2024, 6, 15, 12, 0),
            datetime(2024, 12, 31, 23, 59),
        ],
    })
    path = tmp_path / "temporal.parquet"
    df.to_parquet(path, index=False)
    return str(path)


@pytest.fixture
def large_parquet(tmp_path):
    """Create a larger Parquet file for limit testing."""
    df = pd.DataFrame({
        "id": range(100),
        "category": [f"cat_{i % 5}" for i in range(100)],
        "value": [float(i * 1.5) for i in range(100)],
    })
    path = tmp_path / "large.parquet"
    df.to_parquet(path, index=False)
    return str(path)


class TestPreview:
    """Tests for the preview method."""

    @pytest.mark.asyncio
    async def test_default_limit(self, service, sample_parquet):
        """Preview should return 5 rows by default, as a typed PreviewResult."""
        result = await service.preview(sample_parquet, workspace_id=WS)
        # #585 contract: real rows under ``data`` (not just a formatted string),
        # so a code-native caller can build a DataFrame directly.
        assert result.total_rows == 5
        assert len(result.data) == 5
        names = {r["name"] for r in result.data}
        assert "Alice" in names and "Eve" in names
        # A human/LLM-readable rendering rides along under ``text``.
        assert "Total rows: 5 | Showing first 5" in result.text

    @pytest.mark.asyncio
    async def test_custom_limit(self, service, large_parquet):
        """Preview should respect the limit parameter."""
        result = await service.preview(large_parquet, limit=3, workspace_id=WS)
        assert result.total_rows == 100
        assert len(result.data) == 3

    @pytest.mark.asyncio
    async def test_limit_clamped_high(self, service, sample_parquet):
        """Limit above 10 should be clamped to 10."""
        result = await service.preview(sample_parquet, limit=20, workspace_id=WS)
        # Only 5 rows exist, so showing first 5
        assert len(result.data) == 5

    @pytest.mark.asyncio
    async def test_limit_clamped_low(self, service, sample_parquet):
        """Limit below 1 should be clamped to 1."""
        result = await service.preview(sample_parquet, limit=0, workspace_id=WS)
        assert len(result.data) == 1

    @pytest.mark.asyncio
    async def test_total_row_count_header(self, service, large_parquet):
        """Preview should include total row count."""
        result = await service.preview(large_parquet, limit=2, workspace_id=WS)
        assert result.total_rows == 100

    @pytest.mark.asyncio
    async def test_formatted_output(self, service, sample_parquet):
        """Preview records should carry the real columns and values."""
        result = await service.preview(sample_parquet, limit=2, workspace_id=WS)
        assert set(result.columns) >= {"name", "age", "score"}
        assert result.data[0]["name"]  # a real value, not empty


class TestHostileColumnNames:
    """One dataset, all three read paths, a column label containing a quote.

    ``preview``/``summarize``/``profile_column`` each build their own SELECT, so a
    name needing escaping has to survive all three or the same dataset works in one
    and fails in another. DuckDB permits such labels and pandas produces them.
    """

    @pytest.fixture
    def hostile_parquet(self, tmp_path):
        df = pd.DataFrame({'a"b': ["x", "y", "x"], "n": [1, 2, 3]})
        path = tmp_path / "hostile.parquet"
        df.to_parquet(path, index=False)
        return str(path)

    @pytest.mark.asyncio
    async def test_preview_renders_the_column(self, service, hostile_parquet):
        result = await service.preview(hostile_parquet, workspace_id=WS)

        assert 'a"b' in result.columns
        assert result.data[0]['a"b'] == "x"

    @pytest.mark.asyncio
    async def test_summarize_reports_the_column(self, service, hostile_parquet):
        result = await service.summarize(hostile_parquet, workspace_id=WS)

        stat = next(c for c in result.columns if c.name == 'a"b')
        assert stat.distinct == 2
        assert set(stat.top_values or []) == {"x", "y"}

    @pytest.mark.asyncio
    async def test_profile_column_reads_the_column(self, service, hostile_parquet):
        result = await service.profile_column(hostile_parquet, 'a"b', workspace_id=WS)

        assert 'Column: a"b' in result
        assert "x" in result


class TestSummarize:
    """Tests for the summarize method."""

    @pytest.mark.asyncio
    async def test_column_count(self, service, sample_parquet):
        """Summary should report correct column count as a real field."""
        result = await service.summarize(sample_parquet, workspace_id=WS)
        assert result.column_count == 4

    @pytest.mark.asyncio
    async def test_row_count(self, service, sample_parquet):
        """Summary should expose row_count at the top level (#585 accessor)."""
        result = await service.summarize(sample_parquet, workspace_id=WS)
        assert result.row_count == 5

    @pytest.mark.asyncio
    async def test_null_counts(self, service, parquet_with_nulls):
        """Summary should show null counts as structured per-column stats."""
        result = await service.summarize(parquet_with_nulls, workspace_id=WS)
        by_name = {c.name: c for c in result.columns}
        assert by_name["value"].nulls == 2

    @pytest.mark.asyncio
    async def test_numeric_min_max(self, service, sample_parquet):
        """Summary should carry min/max for numeric columns as fields."""
        result = await service.summarize(sample_parquet, workspace_id=WS)
        age = next(c for c in result.columns if c.name == "age")
        assert "25" in age.min
        assert "35" in age.max

    @pytest.mark.asyncio
    async def test_all_columns_listed(self, service, sample_parquet):
        """Summary should list all columns as records."""
        result = await service.summarize(sample_parquet, workspace_id=WS)
        names = {c.name for c in result.columns}
        assert {"name", "age", "score", "city"} <= names

    @pytest.mark.asyncio
    async def test_zero_min_renders_not_blank(self, service, tmp_path):
        """A numeric min/max of 0 must render as "0", not a blank cell.

        Regression for `str(min_val or '')`, which collapsed a legitimate falsy
        0 to '' — so counts/longitudes/ages whose min is 0 showed blank in the
        text table while the structured field was correct. Assert BOTH the
        structured stat and the human/LLM text agree on "0".
        """
        # `count` has a zero MINIMUM; `lon` has a zero MAXIMUM. Both are the
        # falsy values the buggy `str(x or '')` collapsed to blank — cover the
        # min side and the max side.
        df = pd.DataFrame({"count": [0, 5, 10], "lon": [-122.4, -70.1, 0.0]})
        path = tmp_path / "zeros.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        # Structured fields: the real zeros are rendered, not None/blank (the
        # exact string is "0" or "0.0" depending on DuckDB's MIN/MAX type; the
        # point is it's non-empty and reads as zero, never "").
        by_name = {c.name: c for c in result.columns}
        assert by_name["count"].min is not None
        assert float(by_name["count"].min) == 0.0  # zero min preserved
        assert by_name["lon"].max is not None
        assert float(by_name["lon"].max) == 0.0  # zero max preserved

        # The human/LLM-readable table must not drop the zeros. The columns are
        # fixed-width: Column(30) Type(20) Nulls(10) Distinct(10) Min(20) Max(20).
        # Slice the Min/Max cells by position so we don't confuse them with the
        # Nulls/Distinct zeros elsewhere on the line.
        def _cells(line: str) -> tuple[str, str]:
            min_cell = line[70:90].strip()
            max_cell = line[90:110].strip()
            return min_cell, max_cell

        count_line = next(
            ln for ln in result.text.splitlines() if ln.startswith("count")
        )
        lon_line = next(ln for ln in result.text.splitlines() if ln.startswith("lon"))
        count_min, _ = _cells(count_line)
        _, lon_max = _cells(lon_line)
        assert count_min != "" and float(count_min) == 0.0, (
            f"zero MIN collapsed to blank: min cell={count_min!r} in {count_line!r}"
        )
        assert lon_max != "" and float(lon_max) == 0.0, (
            f"zero MAX collapsed to blank: max cell={lon_max!r} in {lon_line!r}"
        )


class TestProfileColumn:
    """Tests for the profile_column method."""

    @pytest.mark.asyncio
    async def test_numeric_stats(self, service, sample_parquet):
        """Numeric profile should include min, max, mean, percentiles."""
        result = await service.profile_column(sample_parquet, "age", workspace_id=WS)
        assert "Column: age" in result
        assert "Min: 25" in result
        assert "Max: 35" in result
        assert "Mean:" in result
        assert "25th:" in result
        assert "50th (median):" in result
        assert "75th:" in result

    @pytest.mark.asyncio
    async def test_categorical_top_n(self, service, sample_parquet):
        """Categorical profile should show top-N value counts."""
        result = await service.profile_column(sample_parquet, "city", workspace_id=WS)
        assert "Column: city" in result
        assert "Top" in result
        assert "NYC" in result
        assert "LA" in result

    @pytest.mark.asyncio
    async def test_a_column_name_needing_escaping_profiles(self, service, tmp_path):
        """``column_name`` reaches all three profile paths straight from an MCP
        caller, so the quoting has to hold on a hostile label.

        Every other case here uses a plain name, which quotes correctly either
        way. Unlike the enrichment path a failure raises rather than being
        swallowed, but it surfaces as an opaque DuckDB parse error.
        """
        df = pd.DataFrame({'a"b': ["x", "y", "x"], 'n"m': [1, 2, 3]})
        path = tmp_path / "quoted_profile.parquet"
        df.to_parquet(path, index=False)

        categorical = await service.profile_column(str(path), 'a"b', workspace_id=WS)
        assert 'Column: a"b' in categorical
        assert "x" in categorical

        numeric = await service.profile_column(str(path), 'n"m', workspace_id=WS)
        assert 'Column: n"m' in numeric
        assert "Min: 1" in numeric
        assert "Max: 3" in numeric

    @pytest.mark.asyncio
    async def test_temporal_profile(self, service, temporal_parquet):
        """Temporal profile should show min, max, and span."""
        result = await service.profile_column(
            temporal_parquet, "event_date", workspace_id=WS
        )
        assert "Column: event_date" in result
        assert "Min:" in result
        assert "Max:" in result
        assert "Distinct:" in result

    @pytest.mark.asyncio
    async def test_nonexistent_column_raises(self, service, sample_parquet):
        """Profiling a nonexistent column should raise ValueError."""
        with pytest.raises(ValueError, match="not found"):
            await service.profile_column(sample_parquet, "nonexistent", workspace_id=WS)

    @pytest.mark.asyncio
    async def test_null_stats(self, service, parquet_with_nulls):
        """Profile should report correct null counts."""
        result = await service.profile_column(
            parquet_with_nulls, "value", workspace_id=WS
        )
        assert "Nulls: 2" in result
        assert "Non-null: 3" in result

    @pytest.mark.asyncio
    async def test_categorical_with_nulls(self, service, parquet_with_nulls):
        """Categorical profile with nulls should report correctly."""
        result = await service.profile_column(
            parquet_with_nulls, "label", workspace_id=WS
        )
        assert "Nulls: 2" in result
        assert "Non-null: 3" in result


class TestJsonReturnContract:
    """The #585 wire contract at the preview/summarize tool boundary.

    ``preview_dataset``/``summarize_dataset`` emit
    ``json.dumps(result.model_dump(), default=str)`` — the InspectionService is
    covered above, but the serialized shape the sandbox actually parses was not.
    These tests reproduce that exact serialization and assert the record shape
    survives, so a regression (e.g. reverting to a bare formatted string, or a
    non-JSON-safe value) fails here rather than in a live agent turn.
    """

    def _emit(self, result) -> dict:
        """Mirror the tool boundary: model -> model_dump -> JSON -> parse."""
        return json.loads(json.dumps(result.model_dump(), default=str))

    @pytest.mark.asyncio
    async def test_preview_json_is_record_shaped(self, service, sample_parquet):
        result = await service.preview(sample_parquet, limit=2, workspace_id=WS)
        assert isinstance(result, PreviewResult)
        payload = self._emit(result)
        # Sandbox code does payload["data"][i][col] — real records, not a str.
        assert payload["total_rows"] == 5
        assert isinstance(payload["data"], list)
        assert payload["data"][0]["name"]
        assert isinstance(payload["text"], str) and payload["text"]

    @pytest.mark.asyncio
    async def test_summarize_json_is_record_shaped(self, service, sample_parquet):
        result = await service.summarize(sample_parquet, workspace_id=WS)
        assert isinstance(result, SummaryResult)
        payload = self._emit(result)
        # Sandbox code reflexively reads summary["row_count"] and iterates
        # summary["columns"] as {name, type, nulls, ...} records (#585).
        assert payload["row_count"] == 5
        assert payload["column_count"] == 4
        by_name = {c["name"]: c for c in payload["columns"]}
        assert set(by_name) == {"name", "age", "score", "city"}
        assert {"name", "type", "nulls", "distinct", "min", "max"} <= set(
            by_name["age"]
        )

    @pytest.mark.asyncio
    async def test_temporal_values_are_json_safe(self, service, temporal_parquet):
        """`default=str` must keep timestamps/dates serializable (no crash)."""
        result = await service.summarize(temporal_parquet, workspace_id=WS)
        payload = self._emit(result)  # would raise if a value weren't JSON-safe
        by_name = {c["name"]: c for c in payload["columns"]}
        # min/max on a temporal column round-trip as strings.
        assert by_name["event_date"]["min"] is not None


class TestTypeDetection:
    """Tests for static type detection methods."""

    def test_is_numeric(self):
        assert InspectionService._is_numeric("INTEGER")
        assert InspectionService._is_numeric("DOUBLE")
        assert InspectionService._is_numeric("FLOAT")
        assert InspectionService._is_numeric("BIGINT")
        assert InspectionService._is_numeric("DECIMAL(10,2)")
        assert not InspectionService._is_numeric("VARCHAR")
        assert not InspectionService._is_numeric("BOOLEAN")

    def test_is_temporal(self):
        assert InspectionService._is_temporal("DATE")
        assert InspectionService._is_temporal("TIMESTAMP")
        assert InspectionService._is_temporal("TIMESTAMP WITH TIME ZONE")
        assert not InspectionService._is_temporal("VARCHAR")
        assert not InspectionService._is_temporal("INTEGER")

    def test_is_geometry(self):
        assert InspectionService._is_geometry("GEOMETRY")
        assert InspectionService._is_geometry("geometry")
        assert not InspectionService._is_geometry("VARCHAR")


class TestTopValueEnrichment:
    """Text columns must report their actual values, not just a distinct count.

    Min/max are null for non-numeric columns, so without the actual values a
    caller only learns how many distinct values a text column has, never which —
    and can only guess filter literals (``'OR'`` against data holding ``US-OR``).
    """

    async def test_low_cardinality_text_column_reports_its_values(
        self, service, sample_parquet
    ):
        result = await service.summarize(sample_parquet, workspace_id=WS)

        city = next(c for c in result.columns if c.name == "city")
        assert city.min is None and city.max is None  # why top_values must exist
        assert set(city.top_values or []) == {"NYC", "LA", "Chicago"}
        # Most common first: NYC and LA appear twice, Chicago once.
        assert (city.top_values or [])[-1] == "Chicago"

    async def test_values_appear_in_the_text_a_model_reads(
        self, service, sample_parquet
    ):
        """The rendered text and structured payload must not disagree."""
        result = await service.summarize(sample_parquet, workspace_id=WS)

        assert "NYC" in result.text
        assert "use these verbatim in filters" in result.text

    async def test_numeric_columns_are_left_to_min_max(self, service, sample_parquet):
        result = await service.summarize(sample_parquet, workspace_id=WS)

        age = next(c for c in result.columns if c.name == "age")
        assert age.min is not None and age.max is not None
        assert age.top_values is None

    async def test_high_cardinality_text_column_is_not_enumerated(
        self, service, tmp_path
    ):
        """An id/name column is not a vocabulary — enumerating it is noise."""
        df = pd.DataFrame({"uid": [f"user-{i}" for i in range(200)]})
        path = tmp_path / "wide.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        uid = next(c for c in result.columns if c.name == "uid")
        assert uid.distinct == 200
        assert uid.top_values is None

    async def test_values_are_capped_at_the_limit_with_a_more_marker(
        self, pool, tmp_path
    ):
        """More distinct values than the limit: only the top N are listed, and
        the rendered line ends with the truncation marker so the reader knows
        the vocabulary is partial rather than exhaustive."""
        df = pd.DataFrame({"code": [f"C{i:02d}" for i in range(8)] * 2})
        path = tmp_path / "codes.parquet"
        df.to_parquet(path, index=False)
        svc = InspectionService(
            pool=pool, top_values_max_distinct=50, top_values_limit=5
        )

        result = await svc.summarize(str(path), workspace_id=WS)

        code = next(c for c in result.columns if c.name == "code")
        assert code.top_values is not None
        assert len(code.top_values) == 5  # capped at the limit, not all 8
        assert ", …" in result.text  # marker signals the list is truncated

    async def test_a_long_value_is_truncated_in_top_values(self, service, tmp_path):
        """A low-cardinality but long value is capped (57 chars + '...') so it
        cannot bloat the LLM-facing summary."""
        df = pd.DataFrame({"note": ["Z" * 80, "short", "Z" * 80, "short"]})
        path = tmp_path / "notes.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        note = next(c for c in result.columns if c.name == "note")
        long_value = next(v for v in (note.top_values or []) if v.endswith("..."))
        assert len(long_value) == 60  # 57 chars + '...'

    async def test_the_real_failure_case_state_codes(self, service, tmp_path):
        """Regression for benchmark_14: the agent must be able to SEE 'US-OR'."""
        df = pd.DataFrame({
            "IncidentName": [f"Fire {i}" for i in range(6)],
            "POOState": ["US-OR", "US-OR", "US-CA", "US-CA", "US-WA", "US-ID"],
            "DailyAcres": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
        })
        path = tmp_path / "wildfires.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        state = next(c for c in result.columns if c.name == "POOState")
        assert "US-OR" in (state.top_values or [])
        # The bare guess an agent would otherwise make is visibly absent.
        assert "OR" not in (state.top_values or [])
        assert "US-OR" in result.text

    async def test_a_column_name_needing_escaping_is_enriched(self, service, tmp_path):
        """A column named ``a"b`` comes back enriched, not silently skipped.

        Identifier quoting is load-bearing here: a quoting regression is
        swallowed by the enrichment's except and merely drops the vocabulary
        section, so the awkward name must be asserted enriched end to end.
        """
        df = pd.DataFrame({'a"b': ["x", "y", "x", "x"], "n": [1, 2, 3, 4]})
        path = tmp_path / "quoted_column.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        stat = next(c for c in result.columns if c.name == 'a"b')
        assert stat.distinct == 2
        assert stat.nulls == 0
        assert set(stat.top_values or []) == {"x", "y"}
        assert (stat.top_values or [])[0] == "x"

    @pytest.fixture
    def two_text_columns(self, tmp_path):
        """Two low-cardinality text columns — two candidates in one query.

        Two is what makes the one-query and label-attribution assertions
        meaningful; a single candidate could not tell either apart.
        """
        df = pd.DataFrame({
            "region": ["US-OR", "US-CA", "US-OR", "US-CA"],
            "status": ["open", "closed", "open", "open"],
            "acres": [1.0, 2.0, 3.0, 4.0],
        })
        path = tmp_path / "two_text.parquet"
        df.to_parquet(path, index=False)
        return str(path)

    async def test_enrichment_failure_leaves_base_summary_intact(
        self, service, two_text_columns, monkeypatch
    ):
        """A failed enrichment query drops the section, not the summary.

        Pins the documented degradation: base statistics stay useful even when
        enrichment cannot run.
        """
        real_query = service.pool.query

        async def flaky(sql, *args, **kwargs):
            if "ORDER BY count DESC" in sql:  # only the enrichment queries
                raise RuntimeError("top-values query failed")
            return await real_query(sql, *args, **kwargs)

        monkeypatch.setattr(service.pool, "query", flaky)

        result = await service.summarize(two_text_columns, workspace_id=WS)

        assert {c.name for c in result.columns} == {"region", "status", "acres"}
        assert all(c.top_values is None for c in result.columns)
        assert "use these verbatim in filters" not in result.text

    async def test_every_candidate_is_enriched_by_one_query(
        self, service, two_text_columns, monkeypatch
    ):
        """The enrichment costs ONE query however many columns qualify.

        The pool is small (2 by default) and shared with QueryService, so a query
        per candidate held a connection for N round trips on every wide table.
        Counting the queries is the only way to pin that, since the values it
        returns look identical either way.
        """
        enrichment_queries = []
        real_query = service.pool.query

        async def counting(sql, *args, **kwargs):
            if "ORDER BY count DESC" in sql:
                enrichment_queries.append(sql)
            return await real_query(sql, *args, **kwargs)

        monkeypatch.setattr(service.pool, "query", counting)

        result = await service.summarize(two_text_columns, workspace_id=WS)

        region = next(c for c in result.columns if c.name == "region")
        status = next(c for c in result.columns if c.name == "status")
        assert region.top_values and status.top_values, "both columns enriched"
        assert len(enrichment_queries) == 1, (
            f"two candidates must cost one query, got {len(enrichment_queries)}"
        )
        # Each column keeps its own LIMIT, so the branches are UNION ALL'd.
        assert enrichment_queries[0].count("UNION ALL") == 1

    async def test_values_are_re_sorted_most_common_first(
        self, service, two_text_columns, monkeypatch
    ):
        """Frequency order is the contract and the union does not guarantee it.

        A branch's ``ORDER BY`` only decides which rows its ``LIMIT`` keeps; the
        union emits them in whatever order the parallel scans produced. Asserting
        through real DuckDB cannot catch a missing re-sort — on a small local scan
        the rows come back ordered anyway — so the pool returns them deliberately
        shuffled here. Without the re-sort this fails; with it the order holds
        whatever the engine does.
        """
        shuffled = pd.DataFrame({
            "column_name": ["region", "region", "status", "status"],
            "value": ["rare-region", "common-region", "rare-status", "common-status"],
            "count": [1, 99, 2, 98],
        })

        async def out_of_order(sql, *args, **kwargs):
            return shuffled

        monkeypatch.setattr(service.pool, "query", out_of_order)

        stats = [
            ColumnStat(name="region", type="VARCHAR", nulls=0, distinct=2),
            ColumnStat(name="status", type="VARCHAR", nulls=0, distinct=2),
        ]
        await service._attach_top_values(two_text_columns, stats, [], WS)

        assert stats[0].top_values == ["common-region", "rare-region"]
        assert stats[1].top_values == ["common-status", "rare-status"]

    async def test_the_distinct_gate_is_inclusive_at_its_limit(self, pool, tmp_path):
        """The gate is what keeps an id-like column from being enumerated.

        Nothing pinned where it falls, so an off-by-one either enumerated a column
        one past the limit or dropped one exactly at it. Two columns, one on each
        side of a deliberately small limit, in the same summary.

        Constructed with the kwarg rather than by assigning the private attribute,
        so this also covers the parameter → gate wiring that ``app.py`` depends on.
        """
        service = InspectionService(
            pool=pool, top_values_max_distinct=3, top_values_limit=15
        )
        df = pd.DataFrame({
            "at_limit": ["a", "b", "c", "a"],
            "over_limit": ["w", "x", "y", "z"],
        })
        path = tmp_path / "gate.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        at_limit = next(c for c in result.columns if c.name == "at_limit")
        over_limit = next(c for c in result.columns if c.name == "over_limit")
        assert at_limit.distinct == 3 and over_limit.distinct == 4
        assert set(at_limit.top_values or []) == {"a", "b", "c"}
        assert over_limit.top_values is None

    async def test_a_column_name_with_a_single_quote_is_attributed(
        self, service, tmp_path
    ):
        """The label the rows are grouped by is a string literal, not an identifier.

        Each branch escapes the column name twice through different helpers —
        ``sql_quote_identifier`` for the reference and ``sql_quote`` for the label the
        caller attributes rows by. Only the first had a hostile-name test, and a
        broken literal is silent for the same reason: the except drops the whole
        section, so it reads as "no vocabulary" rather than as an error.
        """
        df = pd.DataFrame({"it's": ["x", "y", "x"], "plain": ["p", "p", "q"]})
        path = tmp_path / "quoted_label.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        quoted = next(c for c in result.columns if c.name == "it's")
        plain = next(c for c in result.columns if c.name == "plain")
        assert set(quoted.top_values or []) == {"x", "y"}, "section survived"
        assert quoted.top_values[0] == "x", "and the rows are its own"
        assert set(plain.top_values or []) == {"p", "q"}

    async def test_a_geometry_column_is_never_enumerated(self, service, monkeypatch):
        """Geometry has null min/max, so it clears the low-cardinality gate.

        Without the ``_is_geometry`` guard a boundary column's WKB/WKT lands in the
        text a model reads — the worst defect this enrichment had. Driving
        ``_attach_top_values`` directly is what makes it testable: typing a real
        GEOMETRY column needs DuckDB's spatial extension, which this pool does not
        load, but here the type is whatever the stat says. The stub returns rows
        for BOTH labels, so a geometry stat coming back empty can only be the
        guard and not an empty result.
        """

        async def stubbed(sql, *args, **kwargs):
            return pd.DataFrame({
                "column_name": ["geometry", "city"],
                "value": ["POLYGON ((0 0, 1 1, 1 0, 0 0))", "NYC"],
                "count": [3, 2],
            })

        monkeypatch.setattr(service.pool, "query", stubbed)
        stats = [
            ColumnStat(name="geometry", type="GEOMETRY", nulls=0, distinct=3),
            ColumnStat(name="city", type="VARCHAR", nulls=0, distinct=2),
        ]

        await service._attach_top_values("x.parquet", stats, [], WS)

        assert stats[0].top_values is None, "geometry must not be enumerated"
        assert stats[1].top_values == ["NYC"]

    async def test_values_are_attributed_to_the_right_column(self, service, tmp_path):
        """One query returns every column's values interleaved; the labels sort them.

        Two columns sharing a value is what a positional or order-dependent
        mapping would get wrong, so the fixture makes them overlap.
        """
        df = pd.DataFrame({
            "origin": ["shared", "origin-only", "shared"],
            "destination": ["shared", "dest-only", "dest-only"],
        })
        path = tmp_path / "overlap.parquet"
        df.to_parquet(path, index=False)

        result = await service.summarize(str(path), workspace_id=WS)

        origin = next(c for c in result.columns if c.name == "origin")
        destination = next(c for c in result.columns if c.name == "destination")
        assert set(origin.top_values or []) == {"shared", "origin-only"}
        assert set(destination.top_values or []) == {"shared", "dest-only"}

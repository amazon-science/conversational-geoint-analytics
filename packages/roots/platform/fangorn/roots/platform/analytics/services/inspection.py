"""Inspection service for dataset exploration.

This module provides read-only inspection tools for exploring datasets.
Unlike QueryService, these tools do not persist results — they return
text summaries for the LLM to reason about.
"""

import json
from typing import TYPE_CHECKING, Any, Union

from fangorn.heartwood.duckdb import (
    AsyncDuckDBPool,
    DuckDBResultTypes,
    build_read_expr,
    sql_quote,
    sql_quote_identifier,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.platform.analytics.models.inspection import (
    ColumnStat,
    PreviewResult,
    SummaryResult,
)

if TYPE_CHECKING:
    import pandas as pd

    _Source = Union[str, WorkspaceObject]

_DISPLAY_ELLIPSIS = "..."
_MAX_DISPLAY_VALUE_CHARS = 60


class InspectionService:
    """Service for inspecting datasets without persistence.

    All methods return formatted text strings suitable for LLM consumption.
    No data is written to S3 — these are pure read-only operations.

    Every public method takes the caller's ``workspace_id`` (the owner of the
    source): with scoped storage credentials on, its queries read S3 with
    that workspace's read-only credentials.
    """

    def __init__(
        self,
        pool: AsyncDuckDBPool,
        *,
        top_values_max_distinct: int,
        top_values_limit: int,
    ) -> None:
        self.pool = pool
        self._top_values_max_distinct = top_values_max_distinct
        self._top_values_limit = top_values_limit

    @staticmethod
    def _read_expr(source: "_Source") -> str:
        """Build the appropriate DuckDB read expression for a source.

        Args:
            source: A WorkspaceObject (preferred — carries table_format
                and location) or a bare S3 URI string (format inferred
                from path).
        """
        location = source.location if isinstance(source, WorkspaceObject) else source
        if not location.startswith(("s3://", "s3a://")):
            return f"read_parquet('{sql_quote(location)}')"
        return build_read_expr(source)

    async def _query(self, sql: str, workspace_id: str | None) -> "pd.DataFrame":
        """Run one inspection query as the caller's workspace.

        Raises:
            ScopedStorageUnavailableError: If scoped credentials are on
                and cannot be issued for ``workspace_id``.
        """
        return await self.pool.query(
            sql, result_type=DuckDBResultTypes.PANDAS, workspace_id=workspace_id
        )

    async def _get_column_info(
        self, source: "_Source", workspace_id: str | None
    ) -> "pd.DataFrame":
        """Get column names and types via DESCRIBE.

        Args:
            source: WorkspaceObject or S3 URI string.
            workspace_id: The caller's workspace, which owns ``source``.

        Returns:
            DataFrame with column_name and column_type columns.
        """
        sql = f"DESCRIBE SELECT * FROM {self._read_expr(source)}"  # nosec B608
        return await self._query(sql, workspace_id)

    @staticmethod
    def _is_numeric(ctype: str) -> bool:
        ctype_lower = ctype.lower()
        return any(
            t in ctype_lower
            for t in [
                "int",
                "float",
                "double",
                "decimal",
                "numeric",
                "real",
                "bigint",
                "smallint",
                "tinyint",
                "hugeint",
            ]
        )

    @staticmethod
    def _is_temporal(ctype: str) -> bool:
        ctype_lower = ctype.lower()
        return any(t in ctype_lower for t in ["date", "time", "timestamp", "interval"])

    @staticmethod
    def _is_geometry(ctype: str) -> bool:
        return "geometry" in ctype.lower()

    @staticmethod
    def _value_counts_sql(read_expr: str, columns: list[str], limit: int) -> str:
        """Top ``limit`` values by frequency for every column, in ONE statement.

        One statement for every column: the DuckDB pool is small (2 by default)
        and shared with ``QueryService``, so a query per candidate would hold a
        connection for N round trips on a wide table.

        Each column needs its own ``LIMIT``, so this is a ``UNION ALL`` of
        parenthesised subqueries rather than one grouped query, and each branch
        labels its rows with the column they describe. Ordering is the caller's
        job.

        Shared with ``profile_column()``'s categorical top-N (which passes one
        column) so the escaping, ``CAST`` and ordering live in one place.
        """
        branches = []
        for column in columns:
            safe_col = sql_quote_identifier(column)
            branches.append(
                # nosec B608 -- identifier via sql_quote_identifier, label via sql_quote,
                # read_expr is build_read_expr or a sql_quote'd path, limit is an int
                f"(SELECT '{sql_quote(column)}' AS column_name, "  # nosec B608
                f"CAST({safe_col} AS VARCHAR) AS value, COUNT(*) AS count "
                f"FROM {read_expr} WHERE {safe_col} IS NOT NULL "
                f"GROUP BY {safe_col} ORDER BY count DESC LIMIT {limit})"
            )
        return "\nUNION ALL\n".join(branches)

    @staticmethod
    def _truncate_display(value: str) -> str:
        """Cap an LLM-facing value at ``_MAX_DISPLAY_VALUE_CHARS`` with an ellipsis.

        One definition so summarize()'s enrichment and profile_column()'s top-N
        render the same value identically.
        """
        if len(value) <= _MAX_DISPLAY_VALUE_CHARS:
            return value
        cutoff = _MAX_DISPLAY_VALUE_CHARS - len(_DISPLAY_ELLIPSIS)
        return value[:cutoff] + _DISPLAY_ELLIPSIS

    async def preview(
        self, source: "_Source", limit: int = 5, *, workspace_id: str | None
    ) -> PreviewResult:
        """Preview the first N rows of a dataset.

        Args:
            source: WorkspaceObject or S3 URI string.
            limit: Number of rows to return (1-10, default 5).
            workspace_id: The caller's workspace, which owns ``source``.

        Returns:
            A :class:`PreviewResult` (``total_rows``/``columns``/``data``/
            ``text``): ``data`` is the list of row records (so a code-native
            caller can build a DataFrame directly instead of parsing a formatted
            string), and ``text`` is the same rows rendered for a
            human/LLM reader. A typed model, not a bare dict, is the SDK
            return-type contract this tool must honor.
        """
        limit = max(1, min(10, limit))

        schema_df = await self._get_column_info(source, workspace_id)
        columns = list(schema_df["column_name"])
        types = dict(zip(schema_df["column_name"], schema_df["column_type"]))

        # Build SELECT with geometry truncation
        select_parts = []
        for col in columns:
            safe_col = sql_quote_identifier(col)
            if self._is_geometry(types[col]):
                select_parts.append(
                    f"LEFT(ST_AsText({safe_col}), {_MAX_DISPLAY_VALUE_CHARS}) "
                    f"AS {safe_col}"
                )
            else:
                select_parts.append(safe_col)

        select_clause = ", ".join(select_parts)

        count_sql = f"SELECT COUNT(*) AS cnt FROM {self._read_expr(source)}"  # nosec B608
        count_df: pd.DataFrame = await self._query(count_sql, workspace_id)
        total_rows = int(count_df["cnt"].iloc[0])

        preview_sql = (
            f"SELECT {select_clause} FROM {self._read_expr(source)} LIMIT {limit}"  # nosec B608
        )
        df: pd.DataFrame = await self._query(preview_sql, workspace_id)

        header = f"Total rows: {total_rows:,} | Showing first {len(df)}"
        body = df.to_string(index=False, max_colwidth=80)
        # ``default=str`` keeps timestamps/decimals JSON-safe without changing
        # the values the caller sees in the rendered text.
        records = json.loads(df.to_json(orient="records", date_format="iso"))
        return PreviewResult(
            total_rows=total_rows,
            columns=list(df.columns),
            data=records,
            text=f"{header}\n\n{body}",
        )

    async def summarize(
        self, source: "_Source", *, workspace_id: str | None
    ) -> SummaryResult:
        """Summarize column-level statistics for a dataset.

        Args:
            source: WorkspaceObject or S3 URI string.
            workspace_id: The caller's workspace, which owns ``source``.

        Returns:
            A :class:`SummaryResult` (``row_count``/``column_count``/
            ``columns``/``text``): ``columns`` is a list of
            :class:`ColumnStat` records (``name``/``type``/``nulls``/
            ``distinct``/``min``/``max``/``top_values`` — the last carrying the
            actual values of low-cardinality non-numeric columns) and
            ``text`` is the same rendered as a table. ``row_count`` is exposed
            at the top level because sandbox code reflexively reads
            ``summary['row_count']``. A typed model, not a bare dict, is
            the SDK return-type contract.
        """
        schema_df = await self._get_column_info(source, workspace_id)
        columns = list(schema_df["column_name"])
        types = dict(zip(schema_df["column_name"], schema_df["column_type"]))

        # Build per-column aggregations in a single query
        agg_parts = []
        for col in columns:
            ctype = types[col]
            safe_col = sql_quote_identifier(col)

            agg_parts.append(
                f"COUNT({safe_col}) AS {sql_quote_identifier(f'{col}__count')}"
            )
            agg_parts.append(
                f"COUNT(DISTINCT {safe_col}) AS {sql_quote_identifier(f'{col}__distinct')}"
            )

            # Min/max for numeric and temporal types
            if self._is_numeric(ctype) or self._is_temporal(ctype):
                agg_parts.append(
                    f"MIN({safe_col}) AS {sql_quote_identifier(f'{col}__min')}"
                )
                agg_parts.append(
                    f"MAX({safe_col}) AS {sql_quote_identifier(f'{col}__max')}"
                )

        agg_parts.append("COUNT(*) AS __total_rows")
        agg_sql = f"SELECT {', '.join(agg_parts)} FROM {self._read_expr(source)}"  # nosec B608 -- identifiers via sql_quote_identifier, columns from DESCRIBE schema

        df: pd.DataFrame = await self._query(agg_sql, workspace_id)
        row = df.iloc[0]
        total_rows = int(row["__total_rows"])

        # Build per-column stat records (the structured payload) and the
        # human/LLM-readable table in one pass so they can't drift.
        col_stats: list[ColumnStat] = []
        lines = [f"Dataset: {total_rows:,} rows, {len(columns)} columns", ""]
        lines.append(
            f"{'Column':<30} {'Type':<20} {'Nulls':<10} "
            f"{'Distinct':<10} {'Min':<20} {'Max':<20}"
        )
        lines.append("-" * 110)

        for col in columns:
            ctype = types[col]
            count = int(row[f"{col}__count"])
            distinct = int(row[f"{col}__distinct"])
            nulls = total_rows - count

            if self._is_numeric(ctype) or self._is_temporal(ctype):
                min_val: Any = row[f"{col}__min"]
                max_val: Any = row[f"{col}__max"]
            else:
                min_val = None
                max_val = None

            # Render min/max with an explicit None check — NOT ``min_val or ''``,
            # which would collapse a legitimate falsy value (a numeric 0, an
            # empty string) to blank. Mirror the ColumnStat fields exactly so the
            # human/LLM text and the structured payload can't disagree.
            min_text = "" if min_val is None else str(min_val)
            max_text = "" if max_val is None else str(max_val)
            col_stats.append(
                ColumnStat(
                    name=col,
                    type=ctype,
                    nulls=nulls,
                    distinct=distinct,
                    min=None if min_val is None else str(min_val),
                    max=None if max_val is None else str(max_val),
                )
            )
            lines.append(
                f"{col:<30} {ctype:<20} {nulls:<10} "
                f"{distinct:<10} {min_text:<20} {max_text:<20}"
            )

        await self._attach_top_values(source, col_stats, lines, workspace_id)

        return SummaryResult(
            row_count=total_rows,
            column_count=len(columns),
            columns=col_stats,
            text="\n".join(lines),
        )

    async def _attach_top_values(
        self,
        source: "_Source",
        col_stats: list[ColumnStat],
        lines: list[str],
        workspace_id: str | None,
    ) -> None:
        """Populate ``top_values`` for low-cardinality non-numeric columns.

        Mutates ``col_stats`` in place and appends a rendered section to
        ``lines`` so the structured payload and the text a model reads cannot
        disagree. Best-effort and all-or-nothing: one query enriches every
        candidate, so a failure drops the whole section and leaves the base
        statistics intact rather than failing the call.

        Args:
            source: WorkspaceObject or S3 URI string.
            col_stats: Per-column stats to enrich (mutated).
            lines: Rendered summary lines to extend (mutated).
            workspace_id: The caller's workspace, which owns ``source``.
        """
        candidates = [
            stat
            for stat in col_stats
            if not self._is_numeric(stat.type)
            and not self._is_temporal(stat.type)
            and not self._is_geometry(stat.type)
            and 0 < stat.distinct <= self._top_values_max_distinct
        ]
        if not candidates:
            return

        sql = self._value_counts_sql(
            self._read_expr(source),
            [stat.name for stat in candidates],
            self._top_values_limit,
        )
        try:
            df: pd.DataFrame = await self._query(sql, workspace_id)
        except Exception:  # noqa: BLE001 - the base summary is still useful
            # One query means one failure costs every candidate, so this is the
            # only trace of a summary that silently lost its vocabulary section.
            # exception, not warning: the frame carries the generated UNION ALL,
            # which is the diagnosis, and it is how every other swallowed failure
            # in this package logs.
            logger.bind(workspace_id=getattr(source, "workspace_id", None)).exception(
                f"Top-value enrichment skipped for "
                f"{[stat.name for stat in candidates]} on "
                f"{getattr(source, 'location', source)}"
            )
            return

        # Re-sort per column: a branch's ORDER BY decides which rows its LIMIT
        # keeps, not the order the union emits, and DuckDB runs branches as
        # parallel pipelines. ``top_values`` is most-common-first by contract.
        values_by_column = {
            str(name): group.sort_values("count", ascending=False)["value"].tolist()
            for name, group in df.groupby("column_name", sort=False)
        }
        for stat in candidates:
            values = [
                self._truncate_display(str(v))
                for v in values_by_column.get(stat.name, [])
            ]
            if values:
                stat.top_values = values

        enriched = [stat for stat in col_stats if stat.top_values]
        if not enriched:
            return
        lines.append("")
        lines.append(
            "Values in low-cardinality columns (use these verbatim in filters):"
        )
        for stat in enriched:
            shown = ", ".join(stat.top_values or [])
            more = "" if stat.distinct <= len(stat.top_values or []) else ", …"
            lines.append(f"  {stat.name} ({stat.distinct} distinct): {shown}{more}")

    async def profile_column(
        self,
        source: "_Source",
        column_name: str,
        top_n: int = 10,
        *,
        workspace_id: str | None,
    ) -> str:
        """Profile a single column with type-aware statistics.

        Args:
            source: WorkspaceObject or S3 URI string.
            column_name: Name of the column to profile.
            top_n: Number of top values for categorical columns (default 10).
            workspace_id: The caller's workspace, which owns ``source``.

        Returns:
            Formatted text with column statistics.

        Raises:
            ValueError: If the column does not exist in the dataset.
        """
        schema_df = await self._get_column_info(source, workspace_id)
        col_names = list(schema_df["column_name"])
        if column_name not in col_names:
            raise ValueError(
                f"Column '{column_name}' not found. "
                f"Available columns: {', '.join(col_names)}"
            )

        ctype = str(
            schema_df.loc[schema_df["column_name"] == column_name, "column_type"].iloc[
                0
            ]
        )
        lines = [f"Column: {column_name}", f"Type: {ctype}", ""]

        if self._is_numeric(ctype):
            lines.extend(await self._profile_numeric(source, column_name, workspace_id))
        elif self._is_temporal(ctype):
            lines.extend(
                await self._profile_temporal(source, column_name, workspace_id)
            )
        else:
            lines.extend(
                await self._profile_categorical(
                    source, column_name, top_n, workspace_id
                )
            )

        return "\n".join(lines)

    async def _profile_numeric(
        self, source: "_Source", column: str, workspace_id: str | None
    ) -> list[str]:
        """Profile a numeric column."""
        safe_col = sql_quote_identifier(column)
        sql = (  # nosec B608 -- safe_col from sql_quote_identifier (embedded quotes doubled)
            f"SELECT "  # nosec B608
            f"COUNT({safe_col}) AS non_null, "
            f"COUNT(*) - COUNT({safe_col}) AS nulls, "
            f"COUNT(DISTINCT {safe_col}) AS distinct_count, "
            f"MIN({safe_col}) AS min_val, "
            f"MAX({safe_col}) AS max_val, "
            f"AVG({safe_col}) AS mean_val, "
            f"STDDEV({safe_col}) AS stddev_val, "
            f"PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY {safe_col}) AS p25, "
            f"PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY {safe_col}) AS p50, "
            f"PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY {safe_col}) AS p75 "
            f"FROM {self._read_expr(source)}"
        )
        df = await self._query(sql, workspace_id)
        r = df.iloc[0]

        return [
            "Statistics:",
            f"  Non-null: {int(r['non_null']):,}",
            f"  Nulls: {int(r['nulls']):,}",
            f"  Distinct: {int(r['distinct_count']):,}",
            f"  Min: {r['min_val']}",
            f"  Max: {r['max_val']}",
            f"  Mean: {r['mean_val']:.4f}"
            if r["mean_val"] is not None
            else "  Mean: N/A",
            f"  Stddev: {r['stddev_val']:.4f}"
            if r["stddev_val"] is not None
            else "  Stddev: N/A",
            "",
            "Percentiles:",
            f"  25th: {r['p25']}",
            f"  50th (median): {r['p50']}",
            f"  75th: {r['p75']}",
        ]

    async def _profile_temporal(
        self, source: "_Source", column: str, workspace_id: str | None
    ) -> list[str]:
        """Profile a temporal column."""
        safe_col = sql_quote_identifier(column)
        sql = (  # nosec B608 -- safe_col from sql_quote_identifier (embedded quotes doubled)
            f"SELECT "  # nosec B608
            f"COUNT({safe_col}) AS non_null, "
            f"COUNT(*) - COUNT({safe_col}) AS nulls, "
            f"COUNT(DISTINCT {safe_col}) AS distinct_count, "
            f"MIN({safe_col}) AS min_val, "
            f"MAX({safe_col}) AS max_val "
            f"FROM {self._read_expr(source)}"
        )
        df = await self._query(sql, workspace_id)
        r = df.iloc[0]

        lines = [
            "Statistics:",
            f"  Non-null: {int(r['non_null']):,}",
            f"  Nulls: {int(r['nulls']):,}",
            f"  Distinct: {int(r['distinct_count']):,}",
            f"  Min: {r['min_val']}",
            f"  Max: {r['max_val']}",
        ]

        if r["min_val"] is not None and r["max_val"] is not None:
            try:
                span = r["max_val"] - r["min_val"]
                lines.append(f"  Span: {span}")
            except Exception:
                logger.debug("Could not compute temporal span")

        return lines

    async def _profile_categorical(
        self, source: "_Source", column: str, top_n: int, workspace_id: str | None
    ) -> list[str]:
        """Profile a categorical/string column."""
        safe_col = sql_quote_identifier(column)
        stats_sql = (  # nosec B608 -- safe_col from sql_quote_identifier (embedded quotes doubled)
            f"SELECT "  # nosec B608
            f"COUNT({safe_col}) AS non_null, "
            f"COUNT(*) - COUNT({safe_col}) AS nulls, "
            f"COUNT(DISTINCT {safe_col}) AS distinct_count, "
            f"MIN(LENGTH(CAST({safe_col} AS VARCHAR))) AS min_length, "
            f"MAX(LENGTH(CAST({safe_col} AS VARCHAR))) AS max_length "
            f"FROM {self._read_expr(source)}"
        )
        stats_df = await self._query(stats_sql, workspace_id)
        r = stats_df.iloc[0]

        lines = [
            "Statistics:",
            f"  Non-null: {int(r['non_null']):,}",
            f"  Nulls: {int(r['nulls']):,}",
            f"  Distinct: {int(r['distinct_count']):,}",
            f"  Min length: {int(r['min_length']) if r['min_length'] is not None else 'N/A'}",
            f"  Max length: {int(r['max_length']) if r['max_length'] is not None else 'N/A'}",
            "",
        ]

        top_sql = self._value_counts_sql(self._read_expr(source), [column], top_n)
        top_df = await self._query(top_sql, workspace_id)

        if len(top_df) > 0:
            lines.append(f"Top {len(top_df)} values:")
            for _, row in top_df.iterrows():
                val = self._truncate_display(str(row["value"]))
                lines.append(f"  {val}: {int(row['count']):,}")

        return lines

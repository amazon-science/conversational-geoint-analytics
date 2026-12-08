"""LLM-facing presentation for MCP dataset tools.

`DatasetPresenter` owns how workspace data is serialized back to an agent over
the MCP transport. The same dataset list has two presentations — a compact
JSON summary (`to_json`) and the full markdown listing (`to_string`) — and the
presenter owns both, so the tool handlers only authorize the request and fetch
data, then delegate every rendering decision here.

This wording is behaviourally significant (it steers the agent's next tool
call), so it is characterization-tested. Presentation lives in the MCP
interface adapter, not on the domain services: REST serializes the same data
to typed JSON responses, so each transport owns its own rendering.
"""

import json
from textwrap import dedent

from fangorn.heartwood.enums import SCHEMA_TABLE_NAME_LABEL, FillPattern
from fangorn.heartwood.exceptions import ErrorCode

# Hive partition columns that warrant a WHERE-clause hint in schema previews.
_PARTITION_COLUMNS = ("year", "month", "day", "hour")
# The analytics tool agents should use to query workspace datasets directly.
_SQL_QUERY_TOOL = "roots-platform-analytics_RunSQLQuery"
_SCHEMA_TOOL = "xylem-workspace_GetDatasetSchema"


class DatasetPresenter:
    """Renders workspace datasets for the MCP transport.

    Stateless — each method maps fetched data to the text an agent reads.
    Dataset listings have both a compact JSON form (`to_json`) and a full
    markdown form (`to_string`); schema and search results are markdown only.
    """

    def to_json(
        self, datasets: list, *, total: int | None = None, offset: int = 0
    ) -> str:
        """Serialize datasets as a compact JSON summary for discovery.

        One object per dataset with the fields an agent needs to choose a
        dataset (id, title, structure, format, size, spatial/temporal flags)
        without the full schema. Mirrors `to_string` — same input, terser form.

        When ``total`` exceeds the number of datasets returned, a pagination
        hint is included so the agent knows more results are available.
        """
        summaries = [
            {
                "id": ds.id,
                "title": ds.title or ds.id,
                "structure": ds.structure.value,
                "table_format": ds.table_format.value if ds.table_format else None,
                "size": ds.size,
                "is_spatial": ds.is_spatial,
                "is_temporal": ds.is_temporal,
                "created_at": ds.created_at,
            }
            for ds in datasets
        ]
        effective_total = total if total is not None else len(summaries)
        result: dict = {
            "datasets": summaries,
            "showing": len(summaries),
            "total": effective_total,
            "offset": offset,
        }
        if not summaries and offset > 0 and effective_total > 0:
            result["pagination_hint"] = (
                f"offset={offset} is beyond the {effective_total} available datasets. "
                "Use a smaller offset or omit it to start from the beginning."
            )
        elif effective_total > offset + len(summaries):
            result["pagination_hint"] = (
                f"Showing {len(summaries)} of {effective_total} datasets "
                f"(most recent first, offset={offset}). "
                "Use limit/offset to see more, or SearchDatasets to find specific ones."
            )
        return json.dumps(result, default=str)

    def to_string(
        self,
        datasets: list,
        streaming_schemas: dict[str, list[str]],
        *,
        total: int | None = None,
        offset: int = 0,
    ) -> str:
        """Render the full workspace dataset listing shown to the agent.

        Header + one entry per dataset + a closing workflow note. The note
        adapts when streaming datasets are present (they already carry column
        previews). When results are paginated, a truncation notice is appended.
        """
        lines = self._dataset_lines(datasets, streaming_schemas)
        effective_total = total if total is not None else len(datasets)

        if streaming_schemas:
            note = (
                "**Tip:** Live/streaming datasets shown above already include "
                "column previews — query them directly with "
                f"`{_SQL_QUERY_TOOL}` using SQL (WHERE, GROUP BY, "
                "aggregations). No need to fetch this data from external "
                "sources.\n\n"
                f"For other datasets, call `{_SCHEMA_TOOL}` "
                "to see columns before querying."
            )
        else:
            note = (
                f"**Note:** Call `{_SCHEMA_TOOL}` to see column "
                f"names, then use `{_SQL_QUERY_TOOL}` for queries."
            )

        header = f"Datasets in workspace (showing {len(datasets)} of {effective_total}, most recent first):\n\n"

        pagination_note = ""
        if effective_total > offset + len(datasets):
            pagination_note = (
                f"\n\n---\n"
                f"Showing {len(datasets)} of {effective_total} datasets "
                f"(offset={offset}). Use limit/offset to see more, "
                "or SearchDatasets to find specific ones."
            )

        return header + "\n".join(lines) + f"\n\n{note}" + pagination_note

    def search_to_string(
        self,
        results: list,
        query: str | None,
        primary_workspace_id: str,
        has_more: bool = False,
    ) -> str:
        """Render dataset search results shown to the agent.

        ``results`` is a list of ``(meta, relevance_score)`` pairs. Relevance
        is shown only when a query was given; datasets from a non-primary
        workspace are labelled.
        """
        formatted = []
        for ds, score in results:
            title = ds.title or ds.id
            desc = f" - {ds.description}" if ds.description else ""
            score_str = f" (relevance: {score:.0%})" if query else ""
            workspace_label = (
                f" [workspace: {ds.workspace_id}]"
                if ds.workspace_id != primary_workspace_id
                else ""
            )
            formatted.append(
                f"- **{title}** (id: {ds.id}) [{ds.structure.value}]"
                f"{workspace_label}{score_str}{desc}"
            )

        query_display = query or "(all)"
        return (
            f"Found {len(results)} dataset(s) matching '{query_display}':\n\n"
            + "\n".join(formatted)
            + (
                f"\n\nShowing the first {len(results)}; more datasets match. "
                "Narrow the query or raise limit."
                if has_more
                else ""
            )
            + f"\n\nUse `{_SCHEMA_TOOL}` to inspect a dataset's structure."
        )

    def search_to_json(
        self,
        results: list,
        query: str | None,
        primary_workspace_id: str,
        has_more: bool = False,
    ) -> str:
        """Serialize dataset search results as structured JSON for a caller.

        Mirrors `search_to_string` — same ``(meta, relevance_score)`` pairs —
        but returns machine-readable objects so a programmatic caller (the
        code-native SDK's ``workspace.find``, CEDAR, etc.) can index results
        directly (``results[0]["id"]``) instead of parsing prose. This is the
        default for search: like ``ListWorkspaceDatasets`` (which already
        defaults to ``to_json``), discovery output the agent chains on must be
        data, not a formatted listing.
        """
        matches = [
            {
                "id": ds.id,
                "title": ds.title or ds.id,
                "structure": ds.structure.value,
                "description": ds.description,
                "relevance": round(score, 4) if query else None,
                "workspace_id": ds.workspace_id,
                "is_primary_workspace": ds.workspace_id == primary_workspace_id,
            }
            for ds, score in results
        ]
        return json.dumps(
            {
                "datasets": matches,
                "count": len(matches),
                "has_more": has_more,
                "query": query,
                "next_step": (
                    f"Inspect a dataset's columns with {_SCHEMA_TOOL}(dataset_id=…) "
                    f"or query it with {_SQL_QUERY_TOOL}."
                ),
            },
            default=str,
        )

    def schema_to_string(
        self,
        ds_meta,
        dataset_id: str,
        table_name: str,
        schema_table: str,
        lat_col: str | None,
        lon_col: str | None,
    ) -> str:
        """Render the schema summary text shown to the agent.

        Includes the dataset header, a streaming-fill note, a lat/lon hint when
        no geometry column exists, the DuckDB schema dump, and the SQL
        table-name reminder. The storage location is intentionally omitted — it
        is internal infrastructure; the agent queries by ``table_name`` and the
        gateway resolves the id to a location internally.
        """
        fp = getattr(ds_meta, "fill_pattern", FillPattern.SNAPSHOT)
        fill_line = ""
        if fp == FillPattern.STREAMING:
            fill_line = "\nFill Pattern: streaming (continuously updated)"
        spatial_line = ""
        if lat_col and lon_col:
            spatial_line = (
                f"\nSpatial: No geometry column; coordinates are in "
                f"{lat_col}/{lon_col}."
                f"\n  Use ST_Point({lon_col}, {lat_col}) in SQL to create point "
                "geometry."
            )

        return dedent(f"""
            Dataset: {ds_meta.title or dataset_id}
            Dataset ID: {dataset_id}
            {SCHEMA_TABLE_NAME_LABEL} {table_name}
            Status: {ds_meta.status.value}
            Records: {ds_meta.size or "unknown"}{fill_line}{spatial_line}

            Schema:
            {schema_table}

            For {_SQL_QUERY_TOOL}, use table_name "{table_name}" in your SQL FROM clause.
        """).strip()

    def classify_schema_error(
        self, dataset_id: str, error: Exception
    ) -> tuple[ErrorCode, str]:
        """Map a schema-introspection failure to a code and an agent-facing message.

        Recognizes the common DuckDB/S3 failure modes (missing files,
        permission, timeout) and falls back to the raw error otherwise. The
        storage location is never echoed back — it is internal infrastructure.
        One function yields both, so the code and the message cannot disagree.

        Returns:
            ``(error_code, message)``.
        """
        error_str = str(error).lower()
        if "no files found" in error_str or "does not exist" in error_str:
            return ErrorCode.DATA_UNAVAILABLE, (
                f"Dataset '{dataset_id}' data not found. "
                "It may have been deleted or moved. "
                "Try re-fetching the data from the source."
            )
        if "permission" in error_str or "access denied" in error_str:
            return ErrorCode.PERMISSION_DENIED, (
                f"Permission denied accessing dataset '{dataset_id}'. "
                "Please check storage permissions."
            )
        if "timeout" in error_str:
            return ErrorCode.TIMEOUT, (
                f"Timeout reading dataset '{dataset_id}'. "
                "The file may be too large or storage is slow. Please try again."
            )
        return (
            ErrorCode.UNKNOWN,
            f"Error reading schema for dataset '{dataset_id}': {error}",
        )

    def _dataset_lines(
        self,
        datasets: list,
        streaming_schemas: dict[str, list[str]],
    ) -> list[str]:
        """Build one markdown entry per dataset for the full listing.

        Table name, fill pattern, lat/lon hints, and inline schema previews for
        streaming datasets. The agent references datasets by id/table_name; the
        gateway resolves the id to its storage location internally, so the
        s3:// location is never surfaced — it is internal infrastructure.
        """
        lines: list[str] = []
        for ds in datasets:
            status = "⚠️ expired" if ds.data_expired else "✓"
            title = ds.title or ds.id
            desc = f" - {ds.description}" if ds.description else ""
            table_info = ""
            fill_info = ""
            latlon_info = ""
            table_name = ds.id

            if ds.is_queryable:
                table_name = getattr(ds, "table_name", ds.id)
                table_info = f" [table: {table_name}]"
            if ds.fill_pattern == FillPattern.STREAMING:
                fill_info = " [live/streaming]"
            _sp = (
                ds.dimensions.spatial
                if ds.dimensions and ds.dimensions.spatial
                else None
            )
            lat_c = _sp.latitude_column if _sp else None
            lon_c = _sp.longitude_column if _sp else None
            if lat_c and lon_c:
                latlon_info = f" [coords: {lon_c}/{lat_c}]"

            lines.append(
                f"- **{title}** (id: {ds.id}) [{ds.structure.value}]"
                f"{fill_info}{latlon_info}{table_info} {status}{desc}"
            )

            schema_cols = streaming_schemas.get(ds.id)
            if schema_cols:
                lines.append(f"    columns: {', '.join(schema_cols)}")
                partition_cols = [c for c in schema_cols if c in _PARTITION_COLUMNS]
                if partition_cols:
                    lines.append(
                        f"    ⚡ Partitioned by {', '.join(partition_cols)} — "
                        f"always include a WHERE clause on these columns "
                        f"to avoid scanning the full archive."
                    )
                lines.append(
                    f"    → Query directly with `{_SQL_QUERY_TOOL}` "
                    f'using table "{table_name}" — '
                    f"supports WHERE, GROUP BY, ORDER BY on any column."
                )

        return lines


__all__ = ["DatasetPresenter"]

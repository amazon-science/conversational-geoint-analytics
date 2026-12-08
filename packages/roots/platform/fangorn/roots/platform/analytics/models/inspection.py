"""Result models for the read-only inspection tools (preview/summarize).

``preview`` and ``summarize`` return a fixed, well-known shape that crosses the
SDK boundary and is read structurally by sandbox code (``preview['data']``,
``summary['row_count']``, per-column ``{name, type, nulls, ...}`` records — the
SDK contract). Per the project's Pydantic-for-data-models convention, that
shape is a model, not a bare ``dict[str, Any]``. The tool boundary calls
``.model_dump()`` before ``json.dumps`` so the wire format is byte-for-byte
identical to the hand-built dicts these replaced — this only makes the contract
explicit and type-checked.
"""

from typing import Any

from pydantic import BaseModel, Field


class ColumnStat(BaseModel):
    """Per-column statistics in a ``summarize`` result."""

    name: str = Field(description="Column name")
    type: str = Field(description="DuckDB column type")
    nulls: int = Field(description="Count of null values in the column")
    distinct: int = Field(description="Count of distinct (non-null) values")
    min: str | None = Field(
        default=None,
        description="Minimum value (numeric/temporal columns only), as a string",
    )
    max: str | None = Field(
        default=None,
        description="Maximum value (numeric/temporal columns only), as a string",
    )
    top_values: list[str] | None = Field(
        default=None,
        description=(
            "Most common actual values, for low-cardinality non-numeric columns. "
            "Min/max are meaningless on a text column, so without this a caller "
            "learns a column has N distinct values but never which — and guesses "
            "a filter literal (e.g. 'OR' when the data holds 'US-OR')."
        ),
    )


class PreviewResult(BaseModel):
    """Structured payload returned by ``InspectionService.preview``.

    ``data`` is the list of row records so a code-native caller can build a
    DataFrame directly; ``text`` is the same rows rendered for a human/LLM
    reader.
    """

    total_rows: int = Field(description="Total row count of the dataset")
    columns: list[str] = Field(description="Column names, in order")
    data: list[dict[str, Any]] = Field(
        description="The previewed rows as records (one dict per row)"
    )
    text: str = Field(description="The same rows rendered as human/LLM-readable text")


class SummaryResult(BaseModel):
    """Structured payload returned by ``InspectionService.summarize``.

    ``row_count`` is exposed at the top level because sandbox code reflexively
    reads ``summary['row_count']``; ``columns`` is the per-column stat
    records; ``text`` is the same rendered as a table.
    """

    row_count: int = Field(description="Total row count of the dataset")
    column_count: int = Field(description="Number of columns")
    columns: list[ColumnStat] = Field(description="Per-column statistics")
    text: str = Field(description="The stats rendered as a human/LLM-readable table")

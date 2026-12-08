"""Lineage domain models.

Value objects for the dataset-lineage graph: the rows a lineage store
yields (``InvocationRow``, ``LineageEdgeRow``) and the assembled graph
returned to callers (``LineageNode``, ``LineageEdge``,
``LineageGraphResponse``). These are pure domain types — no persistence
concern lives here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# Recorded status of a tool call, set by the invocation service when it records
# the call and read back by graph assembly to render a failed call distinctly.
# The single Python source for these two values; the UI compares the same
# strings independently across the language boundary.
INVOCATION_COMPLETE = "complete"
INVOCATION_FAILED = "failed"


class InvocationRow(BaseModel, frozen=True):
    """A tool-invocation record yielded by the lineage store."""

    id: str
    workspace_id: str
    execution_id: str | None
    server_id: str
    tool_name: str
    arguments: dict | None
    status: str
    started_at: datetime | None
    completed_at: datetime | None


class LineageEdgeRow(BaseModel, frozen=True):
    """A dataset ↔ invocation edge yielded by the lineage store."""

    workspace_id: str
    invocation_id: str
    dataset_id: str
    direction: str  # "input" or "output"


class LineageNode(BaseModel):
    """A node in the assembled lineage graph — a dataset or an invocation."""

    id: str
    type: Literal["dataset", "invocation"]
    label: str
    # Dataset fields
    dataset_id: str | None = None
    workspace_id: str | None = None
    status: str | None = None
    structure: str | None = None
    source: str | None = None
    is_spatial: bool = False
    # What operation produced the dataset (its ``provenance.transformation``).
    # Lets a reader find a document extraction in the graph by what the platform
    # recorded, rather than by guessing from column names.
    transformation: str | None = None
    # Invocation fields
    server_id: str | None = None
    tool_name: str | None = None
    arguments: dict | None = None
    execution_id: str | None = None
    started_at: str | None = None
    completed_at: str | None = None


class LineageEdge(BaseModel):
    """A directed edge in the assembled lineage graph."""

    source: str = Field(description="Source node ID")
    target: str = Field(description="Target node ID")


class LineageGraphResponse(BaseModel):
    """Complete lineage graph for a dataset or execution."""

    root_id: str
    nodes: list[LineageNode]
    edges: list[LineageEdge]


__all__ = [
    "INVOCATION_COMPLETE",
    "INVOCATION_FAILED",
    "InvocationRow",
    "LineageEdge",
    "LineageEdgeRow",
    "LineageGraphResponse",
    "LineageNode",
]

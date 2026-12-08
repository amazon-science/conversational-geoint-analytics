"""Bounded connector ingest: the continuation cursor.

A connector query tool (WFS, ESRI, STAC) that stops at a per-call bound returns
an ``IngestCursor`` (in its ``IngestStatus`` line, ``fangorn.roots.geospatial.ogc.ingest_status``);
calling the same tool again with it appends the next rows to the dataset the
first call created.

The cursor lives here, not in Roots, because two services read it: the
connector, which resumes the query, and the Xylem gateway, which must refuse a
continuation into a dataset the caller cannot write *before* the connector
appends to it. A cursor grants nothing. It records where a query left off, and
every continuation is authorized like a new call. It is not signed, so nothing
in it is trusted: the workspace is checked against the caller's, and the offset
against the rows the dataset actually holds.

See ``docs/adrs/2026/q4/bounded-connector-ingest.md``.
"""

import base64
import binascii
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# The tool argument a continuation is passed in. The gateway checks any call
# carrying it before dispatch, so the name is namespaced: an ordinary
# pagination ``cursor`` on some other tool must not be mistaken for one.
INGEST_CURSOR_ARG = "ingest_cursor"

_CURSOR_VERSION = 1

IngestState = Literal["complete", "partial", "limit_reached"]
IngestReason = Literal[
    "row_cap", "busy", "dataset_rows", "dataset_bytes", "source_ended", "source_changed"
]
CursorOrdering = Literal["stable", "best_effort"]


class InvalidCursorError(ValueError):
    """A cursor string could not be decoded into an ``IngestCursor``."""


class IngestCursor(BaseModel):
    """Where a connector query left off, so a later call can resume it.

    Opaque to the agent: it is handed back verbatim. Every field is re-checked
    on use, so a tampered cursor can at most re-run a query in the caller's own
    workspace, never reach another one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    v: int = Field(default=_CURSOR_VERSION, description="Cursor format version")
    server: str = Field(
        description="Connector that issued it, e.g. roots-geospatial-ogc"
    )
    layer: str = Field(description="Layer or collection the query reads")
    location: str | None = Field(default=None, description="Spatial filter (WKT)")
    filter_expression: str | None = Field(
        default=None, description="Attribute filter, as the caller passed it"
    )
    sort_by: str | None = Field(
        default=None,
        description="Property the pages are ordered by; None when unsortable",
    )
    anchor: str | None = Field(
        default=None,
        description=(
            "Id of the last feature written. A continuation must find it at "
            "offset - 1, or the source changed and the offset no longer lands "
            "on the next unseen feature"
        ),
    )
    offset: int = Field(ge=0, description="Rows already fetched into the dataset")
    matched: int | None = Field(
        default=None, ge=0, description="Total rows the query matched"
    )
    workspace_id: str = Field(description="Workspace the dataset belongs to")
    dataset_id: str = Field(description="Dataset the continuation appends to")
    snapshot_at: str = Field(description="When the first page was fetched (ISO)")

    @property
    def ordering(self) -> CursorOrdering:
        """How continuations order their pages.

        ``stable``: sorted by a property that probed as unique.
        ``best_effort``: the server's own paging order. Either way, features
        added or removed upstream ahead of the offset shift it; ``anchor``
        is how a continuation detects that and stops instead of skipping or
        repeating features.
        """
        return "stable" if self.sort_by else "best_effort"

    def encode(self) -> str:
        """Serialize to the opaque string handed to the agent.

        Returns:
            URL-safe base64 of the cursor's JSON, unpadded.
        """
        raw = self.model_dump_json(exclude_none=True).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def decode(cls, token: str) -> "IngestCursor":
        """Parse a cursor string an agent passed back.

        Args:
            token: The string from a previous result's ``cursor``.

        Returns:
            The decoded cursor.

        Raises:
            InvalidCursorError: If the string is not a cursor this version reads.
        """
        try:
            padded = token + "=" * (-len(token) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode()))
            cursor = cls.model_validate(data)
        except (binascii.Error, ValueError, ValidationError) as e:
            raise InvalidCursorError(
                "Not a valid cursor: pass the cursor string from the previous "
                "result unchanged."
            ) from e
        if cursor.v != _CURSOR_VERSION:
            raise InvalidCursorError(
                f"Cursor version {cursor.v} is not supported; re-run the query."
            )
        return cursor

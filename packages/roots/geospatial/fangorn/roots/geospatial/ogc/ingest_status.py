"""The completeness contract a cursor-continuable connector tool reports.

A tool that can continue by cursor (``fangorn.roots.geospatial.ogc.ingest``) says how complete
its result is in an ``IngestStatus`` line on its preview, in one wording for
every connector, instead of the ``row_cap`` truncation notice
(``fangorn.roots.core.truncation``), which tells the agent a capped slice is final.
The two coexist: a tool either continues by cursor and reports this status, or
names its ``row_cap`` and lets storage declare truncation — never both.
"""

import json

from mcp.types import TextContent
from pydantic import BaseModel, ConfigDict, Field

from fangorn.heartwood.models.ingest import CursorOrdering, IngestReason, IngestState

_STATUS_PREFIX = "Ingest status: "


class IngestStatus(BaseModel):
    """How complete a connector query's result is, and how to get the rest.

    ``complete``: the dataset holds every matched row. ``partial``: a per-call
    bound stopped it; pass ``cursor`` to fetch more. ``limit_reached``: a hard
    limit stopped it; there is no cursor, so work with the rows held or narrow
    the query.
    """

    model_config = ConfigDict(extra="forbid")

    status: IngestState
    rows: int = Field(ge=0, description="Rows this call added")
    total_rows: int = Field(ge=0, description="Rows the dataset now holds")
    matched: int | None = Field(
        default=None, ge=0, description="Rows the query matched, if counted"
    )
    dataset_max_rows: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Set only when the query matched more than this: the most rows one "
            "dataset may hold, so following cursors stops short of the match"
        ),
    )
    reason: IngestReason | None = Field(
        default=None, description="Why the result is not complete"
    )
    cursor: str | None = Field(
        default=None, description="Pass to the same tool to fetch more"
    )
    ordering: CursorOrdering | None = Field(
        default=None,
        description=(
            "best_effort when the layer has no unique sortable property, so a "
            "continuation follows the server's own paging order, checked "
            "against the last feature read"
        ),
    )
    snapshot_at: str = Field(description="When the first page was fetched (ISO)")

    def render(self) -> str:
        """Render as the machine-readable line appended to the tool's preview.

        Returns:
            ``Ingest status: {json}``, the JSON without null fields.
        """
        body = json.dumps(self.model_dump(exclude_none=True), separators=(",", ":"))
        return f"{_STATUS_PREFIX}{body}"

    def hint(self) -> str:
        """The sentence telling the agent what to do with this result.

        Returns:
            Guidance for a result that is not complete, or ``""``.
        """
        if self.status == "complete":
            return ""
        held = self._held()
        if self.status == "partial" and self.cursor:
            hint = (
                f"Partial result ({held}). To fetch more, call this tool again "
                "with only the ingest_cursor below; the features are appended "
                "to this dataset."
            )
            if self.dataset_max_rows is not None:
                hint += (
                    f" One dataset holds at most {self.dataset_max_rows:,} "
                    "features, so the cursor cannot reach all of them: narrow "
                    "the query (a tighter location or filter) if you need every "
                    "match."
                )
            return hint
        if self.reason == "source_changed":
            return (
                f"Partial result ({held}): the server's data changed while it "
                "was being read (features were added or removed ahead of this "
                "point), so continuing would skip or repeat features. Work with "
                "these as a partial set, or re-run the query for a consistent "
                "one, narrower if it needs many calls."
            )
        if self.reason == "source_ended":
            return (
                f"Partial result ({held}): the server stopped returning "
                "features before reaching its own count, so its data may have "
                "changed. Work with these as a partial set, or narrow the query."
            )
        if self.status == "partial":
            return f"Partial result ({held}). Narrow the query for a complete answer."
        return (
            f"Stopped at this dataset's size limit ({held}). These are the "
            "first features in the server's order, not a representative sample: "
            "work with them as a partial set, or narrow the query for the rest."
        )

    def _held(self) -> str:
        """Say how many rows the dataset holds, against the count if known."""
        if self.matched is None:
            return f"{self.total_rows:,} features held"
        return f"{self.total_rows:,} of {self.matched:,} matching features held"

    def append_to(self, response: list[TextContent]) -> list[TextContent]:
        """Add the hint and status line to the preview, the block the gateway keeps.

        The gateway replaces a dataset result with a receipt and keeps only
        PREVIEW-labelled blocks, so the status rides on the preview rather than
        in a block of its own.

        Args:
            response: The storage response; its first block is the preview.

        Returns:
            The response, its preview extended.
        """
        hint = self.hint()
        lines = [hint, self.render()] if hint else [self.render()]
        preview = response[0]
        response[0] = preview.model_copy(
            update={"text": "\n".join([preview.text, *lines])}
        )
        return response

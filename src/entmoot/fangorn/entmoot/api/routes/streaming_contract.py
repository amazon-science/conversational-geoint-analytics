"""Streaming wire-contract endpoint.

Exposes the SSE event-type taxonomy (fangorn.heartwood.streaming.taxonomy) through
the OpenAPI spec so client codegen (`make codegen-types`) emits it as
generated enums — the UI's rendering rules bind to these instead of
hand-maintained string sets.
"""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from fangorn.heartwood.streaming.taxonomy import (
    ContentSegmentingEventType,
    StreamingEventType,
)

router = APIRouter(tags=["streaming"])


class StreamingTaxonomyResponse(BaseModel):
    """The streaming event taxonomy as served over the wire."""

    event_types: list[StreamingEventType] = Field(
        description="Every event type name emitted on the SSE stream."
    )
    content_segmenting_event_types: list[ContentSegmentingEventType] = Field(
        description=(
            "Event types that close the current content block when rendering "
            "a transcript. All other types are ambient and must not split a "
            "streaming markdown document."
        )
    )


@router.get("/streaming/taxonomy", response_model=StreamingTaxonomyResponse)
async def get_streaming_taxonomy() -> StreamingTaxonomyResponse:
    """Return the SSE event taxonomy (also the OpenAPI anchor for codegen)."""
    return StreamingTaxonomyResponse(
        event_types=list(StreamingEventType),
        content_segmenting_event_types=list(ContentSegmentingEventType),
    )

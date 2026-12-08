"""Integration tests for the streaming taxonomy wire contract.

GET /streaming/taxonomy is the OpenAPI anchor for the SSE event-type
taxonomy (fangorn.heartwood.streaming.taxonomy). The UI's rendering rules — which
event types may split a streaming markdown content block — are generated
from this contract, so the live service must agree with both the heartwood
enums and the generated @fangorn/core const maps.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_streaming_taxonomy.py -v
"""

import httpx
import pytest

from fangorn.heartwood.streaming.taxonomy import (
    ContentSegmentingEventType,
    StreamingEventType,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]


class TestStreamingTaxonomyEndpoint:
    async def test_taxonomy_matches_heartwood_contract(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
    ):
        """The running service serves exactly the heartwood taxonomy.

        A mismatch means the cluster runs a different heartwood than the
        checkout — the UI's generated rendering rules would disagree with
        the events actually on the wire.
        """
        response = await authenticated_client.get(f"{entmoot_url}/streaming/taxonomy")
        assert response.status_code == 200, response.text
        body = response.json()

        assert set(body["event_types"]) == {m.value for m in StreamingEventType}
        assert set(body["content_segmenting_event_types"]) == {
            m.value for m in ContentSegmentingEventType
        }

    async def test_segmenting_types_are_subset_of_event_types(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
    ):
        response = await authenticated_client.get(f"{entmoot_url}/streaming/taxonomy")
        assert response.status_code == 200, response.text
        body = response.json()

        event_types = set(body["event_types"])
        segmenting = set(body["content_segmenting_event_types"])
        assert segmenting <= event_types

        # Mid-text annotation events must be ambient (the malformed-markdown
        # regression): splitting a streamed markdown document on them breaks
        # constructs spanning the boundary.
        for ambient in ("citation", "document", "status", "reasoning"):
            assert ambient in event_types
            assert ambient not in segmenting

    async def test_taxonomy_is_exposed_in_openapi_spec(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
    ):
        """Both enums must be component schemas — codegen depends on it."""
        base = entmoot_url.rsplit("/api/", 1)[0]
        response = await authenticated_client.get(f"{base}/openapi.json")
        assert response.status_code == 200, response.text
        schemas = response.json()["components"]["schemas"]

        assert "StreamingEventType" in schemas
        assert "ContentSegmentingEventType" in schemas
        assert set(schemas["StreamingEventType"]["enum"]) == {
            m.value for m in StreamingEventType
        }
        assert set(schemas["ContentSegmentingEventType"]["enum"]) == {
            m.value for m in ContentSegmentingEventType
        }

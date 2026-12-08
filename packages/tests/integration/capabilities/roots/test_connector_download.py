"""A connector-written object must be downloadable, byte for byte.

The component test for presigned downloads
(``components/xylem/test_blob_download.py``) writes its bytes with boto3 and
registers them through ``/datasets/register``. That isolates the signing logic,
but it also means **no test proves the download path works for an object a
connector actually produced** — and a connector's object differs in every way
that matters here: the key is chosen by the roots-side writer, the metadata is
composed by the gateway's persister rather than by a request body, and the
extension comes from a MIME type the tool picked. A download route that signs a
key it derived itself, or that loses the extension, passes the component test
and fails in front of a user.

This closes that gap without inventing a data source. ``roots-platform-artifacts``
is the platform's representative single-file connector: the caller supplies the
exact bytes (so the assertion can be byte equality rather than "looks
plausible"), it reaches no external host, and it is enabled in every
environment — so this coverage does not evaporate where
``connectors.externalDataEnabled`` is off, which is precisely where a
STAC-based download test would skip.

    SaveArtifact via the gateway
      -> bytes written to S3 by the connector, object registered by the gateway
      -> GET /datasets/{id}/download mints a signed URL
      -> an UNAUTHENTICATED client follows it and gets those same bytes

The last step is the point. Xylem answers 200 with a plausible URL whichever key
it signed, so only fetching the URL — with no session credentials, since the URL
is supposed to carry its own authorization — distinguishes a working download
from an opaque ``NoSuchKey``.

Everything goes through the **xylem gateway** (``xylem_mcp_url``), never the
roots-platform-artifacts pod directly: roots servers never self-register, so calling the
pod directly would write the bytes and catalogue nothing, and there would be no
object to download. Tool names are therefore gateway-qualified
(``roots-platform-artifacts_SaveArtifact``).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/roots/test_connector_download.py -v
"""

import re

import httpx
import pytest
from conftest import create_mcp_session, get_all_mcp_text

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

_SAVE_TOOL = "roots-platform-artifacts_SaveArtifact"

# Markdown, so the content survives normalization unchanged: SaveArtifact strips
# an enclosing code fence and validates structure, and a fence-free markdown
# document is persisted verbatim. That is what lets the assertion below be exact
# byte equality instead of a substring check.
_MIME = "text/markdown"


def _persisted_id(result) -> str | None:
    """The datastore id the gateway reports after registering an output."""
    for text in get_all_mcp_text(result):
        match = re.search(r"persisted to datastore:\s*(\S+)", text)
        if match:
            return match.group(1).rstrip(".")
    return None


@pytest.mark.usefixtures("require_xylem", "require_roots_platform_artifacts")
class TestConnectorWrittenObjectDownloads:
    """The download path works on objects a connector wrote, not just on
    objects a test registered."""

    async def test_presigned_url_returns_the_connector_written_bytes(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        unique_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }
        title = f"Connector download probe {unique_id}"
        content = (
            f"# Connector download probe\n\n"
            f"Run id: {unique_id}\n\n"
            f"Written by roots-platform-artifacts, fetched back through a presigned URL.\n"
        )
        expected_bytes = content.encode("utf-8")
        object_id: str | None = None

        try:
            async with create_mcp_session(
                xylem_mcp_url, mcp_headers, mcp_timeout_standard
            ) as session:
                result = await session.call_tool(
                    name=_SAVE_TOOL,
                    arguments={
                        "title": title,
                        "content": content,
                        "artifact_type": "markdown",
                    },
                )
                # Capture the id before asserting: by this point the connector
                # has already written to S3, so an assertion that raises first
                # would strand the object.
                object_id = _persisted_id(result)
                assert not result.isError, f"SaveArtifact failed: {result.content}"
                assert object_id, (
                    f"Gateway registered no object: {get_all_mcp_text(result)}"
                )

            # The connector's own key and MIME type — not a test's — are what the
            # download route has to work from.
            meta_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/{object_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta_resp.status_code == 200, (
                f"Connector-written object {object_id} is not catalogued: "
                f"{meta_resp.text}"
            )
            meta = meta_resp.json()
            assert meta["location"].startswith("s3://"), (
                f"Object location should be an S3 URI: {meta['location']}"
            )
            assert meta.get("mime_type") == _MIME, (
                f"Expected {_MIME}, got {meta.get('mime_type')!r} — the download "
                f"filename's extension is derived from the stored key, which the "
                f"connector names from this."
            )
            assert meta.get("size") == len(expected_bytes), (
                f"Catalogued size {meta.get('size')} does not match the "
                f"{len(expected_bytes)} bytes handed to the connector."
            )

            download = await authenticated_client.get(
                f"{xylem_url}/datasets/{object_id}/download",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert download.status_code == 200, (
                f"Presign failed for a connector-written object: "
                f"{download.status_code} {download.text}"
            )
            payload = download.json()
            assert payload["expires_in"] > 0, (
                f"A download URL with no lifetime is either permanent or already "
                f"dead: {payload['expires_in']}"
            )
            # Derived from the connector's own key: unsafe characters in the
            # title collapse to underscores, and the extension comes from the
            # stored location rather than from a guess.
            assert payload["filename"] == f"Connector_download_probe_{unique_id}.md", (
                f"Unexpected download filename {payload['filename']!r} — the "
                f"browser has only this name to save the file under."
            )

            # A separate client with NO auth headers: the signed URL is supposed
            # to carry its own authorization. Reusing the authenticated client
            # would hide a URL that only works because a session token came
            # along for the ride.
            async with httpx.AsyncClient(timeout=30.0) as anonymous:
                fetched = await anonymous.get(payload["url"])

            assert fetched.status_code == 200, (
                f"Following the signed URL failed: {fetched.status_code}. S3 "
                f"answers 404/NoSuchKey when the route signed a key it derived "
                f"itself instead of the one the connector wrote — a failure the "
                f"200 above cannot show."
            )
            assert fetched.content == expected_bytes, (
                "The signed URL returned different bytes than the connector was given."
            )
            disposition = fetched.headers.get("content-disposition", "")
            assert "attachment" in disposition, (
                f"Expected an attachment disposition, got {disposition!r}. "
                f"Without it the browser renders the bytes inline, and the "
                f"`download` attribute cannot fix that cross-origin."
            )

            # The two read paths must agree: /content decodes the object as text
            # for the in-app viewer, the signed URL hands over the raw bytes.
            # A key divergence would show up as one of them serving a different
            # object while the other looks fine.
            content_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/{object_id}/content",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert content_resp.status_code == 200, (
                f"Reading the document back failed: {content_resp.text}"
            )
            assert content_resp.json()["content"] == content, (
                "The in-app content read and the presigned download disagree "
                "about what this object holds."
            )
        finally:
            if object_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{object_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )

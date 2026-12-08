"""A presigned download must return the real bytes, not S3's NoSuchKey.

``GET /datasets/{id}/download`` is the only way a BLOB leaves the platform:
``/data`` cannot parse opaque binary and ``/content`` refuses it with 415. The
route hands back a signed URL rather than streaming, so the failure mode is
peculiar — Xylem answers **200 with a plausible URL** whichever key it signed,
and a wrong key only surfaces when the browser follows the link and gets an
opaque ``NoSuchKey`` XML body. Nothing short of fetching the URL distinguishes
the two, which is why this test is here and not in the unit suite.

The divergence is built deliberately, as in ``test_blob_delete.py``: a BLOB
registered through ``/datasets/register`` carries no ``mime_type`` (the endpoint
has no such field), so key reconstruction can only guess ``.bin`` — while the
object really ends ``.tiff``, exactly as the roots-side STAC writer names a
GeoTIFF asset. Any regression that signs the rebuilt key fails here.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_blob_download.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

_GEOTIFF_MIME = "image/tiff; application=geotiff"
_BODY = b"II*\x00fake-geotiff-bytes"


@pytest.mark.usefixtures("require_xylem")
class TestBlobPresignedDownload:
    """A BLOB whose key cannot be reconstructed is still downloadable."""

    async def test_presigned_url_returns_the_bytes_at_the_stored_location(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
        s3_client,
    ) -> None:
        """The signed URL fetches the exact bytes that were written."""
        dataset_id = f"test-blob-download-{unique_id}"
        key = f"{xylem_s3_prefix}/{workspace_id}/integration-test/{dataset_id}.tiff"
        s3 = s3_client
        s3.put_object(
            Bucket=xylem_s3_bucket,
            Key=key,
            Body=_BODY,
            ContentType=_GEOTIFF_MIME,
        )

        try:
            resp = await authenticated_client.post(
                f"{xylem_url}/datasets/register",
                headers={"X-Fangorn-Workspace": workspace_id},
                json={
                    "dataset_id": dataset_id,
                    "source": "integration-test",
                    "title": f"BLOB download probe {unique_id}",
                    "location": f"s3://{xylem_s3_bucket}/{key}",
                    "structure": "blob",
                    # Inert here but non-optional at the endpoint; see the note
                    # in test_blob_delete.py. Notably it is PARQUET, not
                    # ICEBERG — a BLOB that kept the ICEBERG default must also
                    # download, which the unit suite covers.
                    "table_format": "parquet",
                    "size": len(_BODY),
                },
            )
            assert resp.status_code in (200, 201), (
                f"Registering the BLOB failed: {resp.status_code} {resp.text}"
            )

            download = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}/download",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert download.status_code == 200, (
                f"Presign failed: {download.status_code} {download.text}"
            )
            payload = download.json()
            assert payload["expires_in"] > 0
            assert payload["filename"].endswith(".tiff"), (
                f"Expected the stored extension in {payload['filename']!r} — the "
                f"browser has only this name to save the file under."
            )

            # A separate client with no auth headers: the whole point of the
            # signed URL is that it carries its own authorization. Reusing the
            # authenticated client would hide a URL that only works because a
            # session token came along for the ride.
            async with httpx.AsyncClient(timeout=30.0) as anonymous:
                fetched = await anonymous.get(payload["url"])

            assert fetched.status_code == 200, (
                f"Following the signed URL failed: {fetched.status_code}. S3 "
                f"answers 404/NoSuchKey when the route signed a reconstructed "
                f"key (ending '.bin') instead of the stored location — a "
                f"failure invisible in the 200 above."
            )
            assert fetched.content == _BODY, "The URL returned different bytes."
            disposition = fetched.headers.get("content-disposition", "")
            assert "attachment" in disposition, (
                f"Expected an attachment disposition, got {disposition!r}. "
                f"Without it the browser renders the bytes inline, and the "
                f"`download` attribute cannot fix that cross-origin."
            )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            s3.delete_object(Bucket=xylem_s3_bucket, Key=key)

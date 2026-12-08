"""Delete and exists must follow the stored location, not a rebuilt key.

Xylem records where an object lives in ``location``, written by whichever
server created it. Reconstructing the key from metadata instead is a *second,
independent* derivation, and the two only agree while every writer's extension
rule matches xylem's. When they diverge, S3 hides it:

* ``delete_object`` on a key that does not exist returns **success**, so a
  delete of a wrongly-derived key is indistinguishable from a real one — the
  metadata row is dropped and the actual bytes are orphaned with nothing left
  pointing at them.
* ``head_object`` on a wrongly-derived key returns **404**, so ``exists``
  reports a present object as missing, which makes the catalogue mark a live
  dataset expired. No REST route reaches ``exists`` today, so that half is
  covered by unit tests in ``src/xylem/tests/test_datastore.py`` rather than
  here — asserting it through the API would be vacuous.

This test builds the divergence deliberately rather than hoping to stumble on
it. A BLOB registered via ``/datasets/register`` carries no ``mime_type`` (the
endpoint has no such field), so reconstruction can only guess ``.bin`` — while
the object it points at ends ``.tiff``, exactly as the roots-side STAC writer
names it for ``image/tiff; application=geotiff``. Any regression that goes back
to trusting the rebuilt key fails here.

Assertions read S3 directly with the runner's own credentials, because the REST
status code cannot distinguish the failure from success.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_blob_delete.py -v
"""

import httpx
import pytest
from conftest import s3_object_exists

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# The mime type a STAC GeoTIFF asset declares. ``guess_extension`` returns None
# for it unless the ``; application=geotiff`` parameter is stripped first, which
# is what makes ``.tiff`` vs ``.bin`` the observable symptom.
_GEOTIFF_MIME = "image/tiff; application=geotiff"


@pytest.mark.usefixtures("require_xylem")
class TestBlobDeleteFollowsStoredLocation:
    """A BLOB whose key cannot be reconstructed must still be reaped."""

    async def test_delete_removes_object_at_stored_location(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
        s3_client,
    ) -> None:
        """Delete reaps the real object even when the rebuilt key differs.

        Writes a ``.tiff`` object, registers it as a BLOB (so metadata carries
        no mime_type and reconstruction would guess ``.bin``), then deletes the
        dataset and checks the bytes are actually gone from the bucket.
        """
        dataset_id = f"test-blob-delete-{unique_id}"
        # Written directly so the key ends .tiff while metadata cannot say so —
        # the same shape the roots STAC writer produces for a GeoTIFF asset.
        key = f"{xylem_s3_prefix}/{workspace_id}/integration-test/{dataset_id}.tiff"
        s3 = s3_client
        s3.put_object(
            Bucket=xylem_s3_bucket,
            Key=key,
            Body=b"II*\x00fake-geotiff-bytes",
            ContentType=_GEOTIFF_MIME,
        )

        registered = False
        try:
            resp = await authenticated_client.post(
                f"{xylem_url}/datasets/register",
                headers={"X-Fangorn-Workspace": workspace_id},
                json={
                    "dataset_id": dataset_id,
                    "source": "integration-test",
                    "title": f"BLOB delete probe {unique_id}",
                    "location": f"s3://{xylem_s3_bucket}/{key}",
                    "structure": "blob",
                    # Required by the endpoint even for a BLOB, which has no
                    # meaningful table format — a harvested one carries None,
                    # but the field is non-optional here and rejects null. The
                    # value is inert for this test: key derivation reads
                    # structure and mime_type, never table_format.
                    "table_format": "parquet",
                    "size": 20,
                },
            )
            assert resp.status_code in (200, 201), (
                f"Registering the BLOB failed: {resp.status_code} {resp.text}"
            )
            registered = True

            # Precondition: the object really is where we put it. Without this,
            # a later "it's gone" assertion could pass because it was never
            # there — the test would be green for the wrong reason.
            assert s3_object_exists(s3, xylem_s3_bucket, key), (
                f"Setup failed: s3://{xylem_s3_bucket}/{key} was not written."
            )

            delete_resp = await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert delete_resp.status_code == 200, (
                f"Delete failed: {delete_resp.status_code} {delete_resp.text}"
            )
            registered = False

            assert not s3_object_exists(s3, xylem_s3_bucket, key), (
                f"Object survived the delete: s3://{xylem_s3_bucket}/{key}. "
                f"The delete path derived a key from metadata (which would end "
                f"'.bin') instead of following the stored location, so S3 "
                f"reported success while orphaning the real object — and the "
                f"metadata row that pointed at it is now gone."
            )
        finally:
            if registered:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
            # Unconditional: if the delete under test did not reap the object,
            # cleaning up here is the only thing that keeps a failing run from
            # leaving litter in the shared bucket.
            s3.delete_object(Bucket=xylem_s3_bucket, Key=key)

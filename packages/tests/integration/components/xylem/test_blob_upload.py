"""Presigned upload over the WorkspaceObject lifecycle, against real S3.

``POST /upload/presign`` creates a PENDING workspace object and signs a PUT for
its stored location; ``POST /upload/complete`` takes that object's id and
nothing else, and flips it to COMPLETE once the bytes are there. The unit suite
pins each rule over mocked ports. What only a live round trip can show:

- the signed URL accepts the bytes, and the stored location names the key they
  actually landed under — presign answers 201 with a plausible URL whatever key
  it signed, and nothing short of following it tells a good key from a bad one;
- the size complete records is the one S3 reports;
- complete refuses to touch anything that is not a pending upload in the
  caller's own workspace, so it can never overwrite another object's metadata.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_blob_upload.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

_MIME = "text/markdown"
_BODY = b"# Presigned upload probe\n\nbytes that must survive the round trip.\n"


async def _presign(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str, title: str
) -> dict:
    response = await client.post(
        f"{xylem_url}/upload/presign",
        headers={"X-Fangorn-Workspace": workspace_id},
        json={
            "title": title,
            "description": "Integration probe for the presigned PUT path",
            "mime_type": _MIME,
            "structure": "unstructured",
        },
    )
    assert response.status_code == 201, (
        f"Presign failed: {response.status_code} {response.text}"
    )
    return response.json()


async def _put(upload_url: str) -> None:
    # A separate client with no auth headers: the signed URL is supposed to
    # carry its own authorization. Reusing the authenticated client would hide a
    # URL that only works because a session token rode along. The Content-Type
    # must match what was signed or S3 answers 403 SignatureDoesNotMatch.
    async with httpx.AsyncClient(timeout=60.0) as anonymous:
        put = await anonymous.put(
            upload_url, content=_BODY, headers={"Content-Type": _MIME}
        )
    assert put.status_code == 200, (
        f"PUT to the signed URL failed: {put.status_code} {put.text}"
    )


async def _get(client: httpx.AsyncClient, xylem_url: str, ws: str, object_id: str):
    return await client.get(
        f"{xylem_url}/datasets/{object_id}", headers={"X-Fangorn-Workspace": ws}
    )


async def _cleanup(
    client, xylem_url, workspace_id, object_id, s3_client, bucket, key
) -> None:
    await client.delete(
        f"{xylem_url}/datasets/{object_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    if key:
        s3_client.delete_object(Bucket=bucket, Key=key)


@pytest.mark.usefixtures("require_xylem")
class TestBlobPresignedUpload:
    """A file uploaded against a signed URL becomes a readable workspace object."""

    async def test_presigned_upload_round_trips_through_the_catalogue(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        s3_client,
    ) -> None:
        """Presign, PUT, complete — then the object reads back byte-exact."""
        headers = {"X-Fangorn-Workspace": workspace_id}
        minted = await _presign(
            authenticated_client, xylem_url, workspace_id, f"probe {unique_id}.md"
        )
        object_id = minted["ref"]["id"]
        s3_key = minted["s3_key"]

        try:
            # Workspace containment, asserted the way validate_workspace_location
            # decides it.
            assert (
                s3_key.startswith(f"{workspace_id}/") or f"/{workspace_id}/" in s3_key
            ), f"Signed key {s3_key!r} is not inside workspace {workspace_id}."
            assert "location" not in minted["ref"]

            # Presign created the object: it is catalogued, PENDING, and already
            # points at exactly the key that was signed.
            pending = await _get(
                authenticated_client, xylem_url, workspace_id, object_id
            )
            assert pending.status_code == 200, pending.text
            assert pending.json()["status"] == "pending"
            assert pending.json()["location"] == f"s3://{xylem_s3_bucket}/{s3_key}"
            assert pending.json()["source"] == "user-upload"

            await _put(minted["upload_url"])

            complete = await authenticated_client.post(
                f"{xylem_url}/upload/complete", headers=headers, json={"id": object_id}
            )
            assert complete.status_code == 200, (
                f"Complete failed: {complete.status_code} {complete.text}"
            )
            ref = complete.json()
            assert ref["id"] == object_id
            assert "location" not in ref
            assert ref["size"] == len(_BODY), (
                f"Recorded size {ref['size']} is not the {len(_BODY)} bytes S3 holds."
            )

            done = (
                await _get(authenticated_client, xylem_url, workspace_id, object_id)
            ).json()
            assert done["status"] == "complete"
            assert done["location"] == f"s3://{xylem_s3_bucket}/{s3_key}"

            # Catalogued, not merely written: an object absent from the listing
            # is invisible to the UI and to every tool that resolves by id.
            listing = await authenticated_client.get(
                f"{xylem_url}/datasets", headers=headers
            )
            assert listing.status_code == 200, listing.text
            assert object_id in {d["id"] for d in listing.json()["items"]}

            # Upload then download against one object: the download side is
            # untouched code, so a mismatch localizes the fault to upload.
            download = await authenticated_client.get(
                f"{xylem_url}/datasets/{object_id}/download", headers=headers
            )
            assert download.status_code == 200, download.text
            async with httpx.AsyncClient(timeout=60.0) as anonymous:
                fetched = await anonymous.get(download.json()["url"])
            assert fetched.status_code == 200
            assert fetched.content == _BODY, "The bytes did not survive the round trip."
        finally:
            await _cleanup(
                authenticated_client,
                xylem_url,
                workspace_id,
                object_id,
                s3_client,
                xylem_s3_bucket,
                s3_key,
            )

    async def test_completing_before_the_put_is_409_and_stays_pending(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """No bytes yet is recoverable, not terminal: the upload stays PENDING,
        and — unlike before presign created the row — it is deletable by id."""
        headers = {"X-Fangorn-Workspace": workspace_id}
        minted = await _presign(
            authenticated_client, xylem_url, workspace_id, f"early {unique_id}.md"
        )
        object_id = minted["ref"]["id"]

        complete = await authenticated_client.post(
            f"{xylem_url}/upload/complete", headers=headers, json={"id": object_id}
        )

        assert complete.status_code == 409, complete.text
        assert "PUT the file" in complete.json()["detail"]
        still = await _get(authenticated_client, xylem_url, workspace_id, object_id)
        assert still.json()["status"] == "pending"

        deleted = await authenticated_client.delete(
            f"{xylem_url}/datasets/{object_id}", headers=headers
        )
        assert deleted.status_code in (200, 204), deleted.text
        gone = await _get(authenticated_client, xylem_url, workspace_id, object_id)
        assert gone.status_code == 404

    async def test_completing_twice_is_409_and_changes_nothing(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        s3_client,
    ) -> None:
        headers = {"X-Fangorn-Workspace": workspace_id}
        minted = await _presign(
            authenticated_client, xylem_url, workspace_id, f"twice {unique_id}.md"
        )
        object_id = minted["ref"]["id"]
        try:
            await _put(minted["upload_url"])
            first = await authenticated_client.post(
                f"{xylem_url}/upload/complete", headers=headers, json={"id": object_id}
            )
            assert first.status_code == 200, first.text
            after_first = (
                await _get(authenticated_client, xylem_url, workspace_id, object_id)
            ).json()

            second = await authenticated_client.post(
                f"{xylem_url}/upload/complete", headers=headers, json={"id": object_id}
            )

            assert second.status_code == 409, second.text
            after_second = (
                await _get(authenticated_client, xylem_url, workspace_id, object_id)
            ).json()
            assert after_second == after_first
        finally:
            await _cleanup(
                authenticated_client,
                xylem_url,
                workspace_id,
                object_id,
                s3_client,
                xylem_s3_bucket,
                minted["s3_key"],
            )

    async def test_complete_refuses_an_existing_object_and_leaves_it_intact(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """/complete with an existing object's id is refused, and the object —
        dimensions, provenance, schema — reads back unchanged."""
        headers = {"X-Fangorn-Workspace": workspace_id}
        dataset_id = f"test-upload-guard-{unique_id}"
        created = await authenticated_client.post(
            f"{xylem_url}/datasets",
            headers=headers,
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": [{"id": 1}],
            },
        )
        assert created.status_code == 201, created.text
        try:
            before = (
                await _get(authenticated_client, xylem_url, workspace_id, dataset_id)
            ).json()

            complete = await authenticated_client.post(
                f"{xylem_url}/upload/complete", headers=headers, json={"id": dataset_id}
            )

            assert complete.status_code == 409, complete.text
            after = (
                await _get(authenticated_client, xylem_url, workspace_id, dataset_id)
            ).json()
            assert after == before, "A refused completion still changed the object."
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}", headers=headers
            )

    async def test_another_workspace_cannot_complete_an_upload(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
        xylem_s3_bucket: str,
        s3_client,
    ) -> None:
        """Scoped to the caller's workspace, and indistinguishable from absent —
        a 409 would confirm to workspace 2 that the id exists in workspace 1."""
        minted = await _presign(
            ws1_client, xylem_url, ws1_workspace_id, f"ws1-only {unique_id}.md"
        )
        object_id = minted["ref"]["id"]
        try:
            await _put(minted["upload_url"])

            foreign = await ws2_client.post(
                f"{xylem_url}/upload/complete",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
                json={"id": object_id},
            )

            assert foreign.status_code == 404, foreign.text
            owned = await _get(ws1_client, xylem_url, ws1_workspace_id, object_id)
            assert owned.json()["status"] == "pending"
        finally:
            await _cleanup(
                ws1_client,
                xylem_url,
                ws1_workspace_id,
                object_id,
                s3_client,
                xylem_s3_bucket,
                minted["s3_key"],
            )

    async def test_presign_refuses_a_client_chosen_source(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Provenance is fixed server-side; a request still carrying ``source``
        is told so rather than having it silently ignored."""
        response = await authenticated_client.post(
            f"{xylem_url}/upload/presign",
            headers={"X-Fangorn-Workspace": workspace_id},
            json={
                "title": f"sourced {unique_id}.md",
                "mime_type": _MIME,
                "source": "anything-i-like",
            },
        )

        assert response.status_code == 422, response.text

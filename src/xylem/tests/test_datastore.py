"""Tests for datastore object handlers."""

from io import BytesIO
from unittest.mock import AsyncMock, patch

import geopandas as gpd
import pytest
from geojson_pydantic import Feature, FeatureCollection

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.objects import SpatialTableObject
from fangorn.xylem.infrastructure.persistence import S3ObjectHandler


@pytest.fixture
def mock_s3_client():
    """Create a mock async S3 client."""
    mock_client = AsyncMock()

    # Create a mock for the file-like object returned by Body.read()
    mock_body = AsyncMock()
    mock_body.read = AsyncMock()

    # Set up the get_object response
    mock_client.get_object = AsyncMock(
        return_value={
            "Body": mock_body,
            "ContentType": "application/vnd.apache.parquet",
            "ContentLength": 123,
            "Metadata": {
                "x-amz-meta-xylem-id": "test-key",
                "x-amz-meta-xylem-scope": "test-session",
                "x-amz-meta-xylem-title": "Test dataset",
                "x-amz-meta-xylem-description": "Test dataset description",
            },
        }
    )

    # Set up the put_object response (typically just returns metadata)
    mock_client.put_object = AsyncMock(
        return_value={"ETag": '"mock-etag"', "VersionId": "mock-version-id"}
    )

    return mock_client


@pytest.fixture
def mock_aws_client(mock_s3_client):
    """Patch the fangorn.heartwood.aws client seam to yield our mock client."""
    # Create a context manager that returns our mock client
    context_manager = AsyncMock()
    context_manager.__aenter__ = AsyncMock(return_value=mock_s3_client)
    context_manager.__aexit__ = AsyncMock(return_value=None)

    # Reads go through workspace_s3_client, writes through aws_client; both
    # yield the same mock here.
    with (
        patch(
            "fangorn.xylem.infrastructure.persistence.s3_handler.aws_client",
            return_value=context_manager,
        ),
        patch(
            "fangorn.xylem.infrastructure.persistence.s3_handler.workspace_s3_client",
            return_value=context_manager,
        ),
    ):
        yield context_manager


@pytest.fixture
def sample_geojson() -> FeatureCollection:
    return FeatureCollection(
        type="FeatureCollection",
        features=[
            Feature(
                type="Feature",
                geometry={"type": "Point", "coordinates": [0, 0]},
                properties={"name": "test"},
            )
        ],
    )


@pytest.fixture
def sample_parquet_data(sample_geojson) -> bytes:
    """Sample parquet data that will be returned by the mock get_object."""
    df = gpd.GeoDataFrame.from_features(sample_geojson)
    df = df[["name", "geometry"]]
    buffer = BytesIO()
    df.to_parquet(buffer)
    return buffer.getvalue()


@pytest.fixture
def mock_get_object_response(mock_s3_client, sample_parquet_data):
    """Configure the mock_s3_client's get_object method to return sample data."""
    mock_s3_client.get_object.return_value[
        "Body"
    ].read.return_value = sample_parquet_data
    return mock_s3_client


@pytest.fixture
def mock_put_object_response(mock_s3_client):
    mock_s3_client.put_object.return_value = {
        "ETag": '"mock-etag"',
        "VersionId": "mock-version-id",
    }
    return mock_s3_client


@pytest.fixture
def mock_datastore_handler(mock_aws_client):
    """Returns an S3ObjectHandler instance that uses the mocked session."""
    handler = S3ObjectHandler(
        bucket="test-bucket",
        prefix="test-prefix",
    )
    return handler


class TestS3ObjectHandler:
    @pytest.mark.asyncio
    async def test_get_object(
        self,
        mock_datastore_handler,
        mock_get_object_response,
        sample_parquet_data,
        sample_geojson,
    ):
        obj = SpatialTableObject(
            meta=WorkspaceObjectMeta(
                workspace_id="test-session",
                id="test-object",
                structure=DataStructure.STRUCTURED,
                dimensions=Dimensions(spatial=SpatialInfo()),
                source="TestData",
                content_type="application/geo+json",
                tool_call={"id": "tc-test", "name": "Test Tool", "args": {}},
                location="s3://test-bucket/test-session/test-object",
                size=0,
            ),
            data=sample_geojson,
        )

        result = await mock_datastore_handler.get(obj.meta)

        assert isinstance(result, FeatureCollection)
        assert len(result.features) == len(sample_geojson.features)

        mock_get_object_response.get_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/test-session/TestData/test-object.parquet",
        )

    @pytest.mark.asyncio
    async def test_put_object(
        self,
        mock_datastore_handler,
        mock_put_object_response,
        sample_geojson,
        sample_parquet_data,
    ):
        obj = SpatialTableObject(
            meta=WorkspaceObjectMeta(
                workspace_id="test-session",
                id="test-key",
                structure=DataStructure.STRUCTURED,
                dimensions=Dimensions(spatial=SpatialInfo()),
                title="Test dataset",
                source="TestTool",
                description="Test dataset description",
                tool_call={"id": "tc-test", "name": "Test Tool", "args": {}},
                size=len(sample_geojson.features),
            ),
            data=sample_geojson,
        )

        await mock_datastore_handler.put(obj)

        mock_put_object_response.put_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/test-session/TestTool/test-key.parquet",
            Body=sample_parquet_data,
            ContentType="application/vnd.apache.parquet",
            Metadata={
                "xylem-id": "test-key",
                "xylem-workspace_id": "test-session",
                "xylem-source": "TestTool",
            },
        )


class TestBlobKeyDerivation:
    """The BLOB write/delete key must not disagree.

    roots writes a BLOB's S3 key with a mime-derived extension, stripping MIME
    parameters first; xylem reconstructs that key here. When the two disagree,
    ``delete_object`` still succeeds (S3 deletes are idempotent and do not 404),
    so the metadata row is dropped while the real object is orphaned with
    nothing left pointing at it. These tests pin the xylem half of the fix.

    The roots half is pinned in its own suite
    (``roots/tests/common/test_storage_persist_blob.py``) rather than imported
    here: ``roots`` is not a xylem dependency, so importing it would resolve
    whatever ``roots`` happens to be installed rather than the source under
    test. CI syncs with ``--no-editable``, so that import read a stale wheel in
    site-packages and failed with ``ImportError`` while passing locally against
    an editable checkout. The shared contract is the literal ``.tiff`` below —
    asserted independently on both sides.
    """

    def test_parameterized_mime_matches_roots_writer(self, mock_datastore_handler):
        """A parameterized GeoTIFF resolves to the same ext roots wrote."""
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )

        # Must land on .tiff — never .bin. roots' writer is asserted against the
        # same literal in test_parameterized_geotiff_mime_gets_clean_extension.
        assert mock_datastore_handler._default_ext(meta) == ".tiff"

    @pytest.mark.asyncio
    async def test_delete_prefers_stored_location(
        self, mock_datastore_handler, mock_s3_client
    ):
        """Delete targets the location the writer recorded, not a guess."""
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            location="s3://test-bucket/test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )
        mock_s3_client.delete_object = AsyncMock(return_value={})

        assert await mock_datastore_handler.delete(meta) is True

        mock_s3_client.delete_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
        )

    @pytest.mark.asyncio
    async def test_delete_falls_back_when_location_absent(
        self, mock_datastore_handler, mock_s3_client
    ):
        """With no location, reconstruction still produces the right key."""
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )
        mock_s3_client.delete_object = AsyncMock(return_value={})

        await mock_datastore_handler.delete(meta)

        mock_s3_client.delete_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
        )

    @pytest.mark.asyncio
    async def test_delete_ignores_out_of_scope_location(
        self, mock_datastore_handler, mock_s3_client
    ):
        """A location in another bucket must never be deleted from."""
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            location="s3://someone-elses-bucket/secrets/key.tiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )
        mock_s3_client.delete_object = AsyncMock(return_value={})

        await mock_datastore_handler.delete(meta)

        mock_s3_client.delete_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
        )

    @pytest.mark.asyncio
    async def test_exists_checks_stored_location(
        self, mock_datastore_handler, mock_s3_client
    ):
        """exists() must head the stored location, not a rebuilt key.

        A miss here is not a silent orphan like delete — it is worse in a
        different way: ``exists`` returning False makes the catalogue mark a
        perfectly live dataset expired. Reconstruction cannot know an externally
        registered BLOB's extension (no mime_type to guess from), so it would
        head ``.bin``, get a 404, and declare the object gone.
        """
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Externally registered asset",
            source="roots-geospatial-stac",
            location="s3://test-bucket/test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )
        mock_s3_client.head_object = AsyncMock(return_value={})

        assert await mock_datastore_handler.exists(meta) is True

        mock_s3_client.head_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
        )

    @pytest.mark.asyncio
    async def test_delete_ignores_location_in_another_workspace(
        self, mock_datastore_handler, mock_s3_client
    ):
        """A same-bucket location under another workspace is never deleted."""
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            location="s3://test-bucket/test-prefix/ws-2/roots-geospatial-stac/other.tiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )
        mock_s3_client.delete_object = AsyncMock(return_value={})

        await mock_datastore_handler.delete(meta)

        mock_s3_client.delete_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("location", "expected_key"),
        [
            (
                "s3://test-bucket/test-prefix/ws-2/roots-geospatial-stac/other.tiff",
                "test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
            ),
            (
                "s3://test-bucket/test-prefix/ws-1/roots-geospatial-stac/stored.tiff",
                "test-prefix/ws-1/roots-geospatial-stac/stored.tiff",
            ),
        ],
        ids=["other-workspace", "own-workspace"],
    )
    async def test_get_raw_reads_stored_location_only_in_workspace(
        self, mock_datastore_handler, mock_s3_client, location, expected_key
    ):
        """get_raw follows the stored key only inside the object's workspace."""
        meta = WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            location=location,
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )
        body = AsyncMock()
        body.read = AsyncMock(return_value=b"bytes")
        mock_s3_client.get_object = AsyncMock(return_value={"Body": body})

        assert await mock_datastore_handler.get_raw(meta) == b"bytes"

        mock_s3_client.get_object.assert_called_once_with(
            Bucket="test-bucket", Key=expected_key
        )


class TestPresignedDownload:
    """The presigned GET that lets a browser pull a BLOB's bytes.

    A URL signed for the wrong key is the failure mode worth guarding: it
    returns 200 to the app and then fails in the browser as S3's opaque
    NoSuchKey XML, which no UI can catch and no user can act on.
    """

    @pytest.fixture
    def blob_meta(self) -> WorkspaceObjectMeta:
        return WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="blob-1",
            structure=DataStructure.BLOB,
            title="Harvested asset",
            source="roots-geospatial-stac",
            mime_type="image/tiff; application=geotiff",
            location="s3://test-bucket/test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff",
            tool_call={"id": "tc-1", "name": "DownloadAsset", "args": {}},
        )

    @pytest.mark.asyncio
    async def test_signs_the_stored_location_not_a_rebuilt_key(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        """Same authoritative-location rule as delete/exists/get_raw."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        url, _ = await mock_datastore_handler.generate_presigned_get_url(blob_meta)

        assert url == "https://signed"
        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert (
            kwargs["Params"]["Key"]
            == "test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff"
        )
        assert kwargs["Params"]["Bucket"] == "test-bucket"

    @pytest.mark.asyncio
    async def test_reconstructs_the_key_when_no_location_is_stored(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        blob_meta.location = None
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        await mock_datastore_handler.generate_presigned_get_url(blob_meta)

        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert (
            kwargs["Params"]["Key"]
            == "test-prefix/ws-1/roots-geospatial-stac/blob-1.tiff"
        )

    @pytest.mark.asyncio
    async def test_offers_the_bytes_as_an_attachment(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        """Without Content-Disposition the browser renders a GeoTIFF inline (or
        saves it under the last path segment) instead of downloading it."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        _, filename = await mock_datastore_handler.generate_presigned_get_url(
            blob_meta, filename="Harvested asset.tiff"
        )

        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert filename == "Harvested_asset.tiff"
        assert (
            kwargs["Params"]["ResponseContentDisposition"]
            == 'attachment; filename="Harvested_asset.tiff"'
        )
        assert kwargs["Params"]["ResponseContentType"] == (
            "image/tiff; application=geotiff"
        )

    @pytest.mark.asyncio
    async def test_falls_back_to_the_key_basename(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        """An untitled object still downloads under a real name."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        _, filename = await mock_datastore_handler.generate_presigned_get_url(blob_meta)

        assert filename == "blob-1.tiff"

    @pytest.mark.asyncio
    async def test_a_quote_in_the_name_cannot_escape_the_header(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        """Titles are user-supplied, and the name lands in a quoted header
        value — so a quote or a newline must not survive into it."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        _, filename = await mock_datastore_handler.generate_presigned_get_url(
            blob_meta, filename='eviL"; x=y\r\nSet-Cookie: a=b'
        )

        assert '"' not in filename
        assert "\r" not in filename and "\n" not in filename
        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        disposition = kwargs["Params"]["ResponseContentDisposition"]
        assert disposition == f'attachment; filename="{filename}"'
        assert disposition.count('"') == 2

    @pytest.mark.asyncio
    async def test_a_dotfile_name_does_not_survive(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        _, filename = await mock_datastore_handler.generate_presigned_get_url(
            blob_meta, filename="../../.bashrc"
        )

        assert filename == "bashrc"

    @pytest.mark.asyncio
    async def test_expiry_is_passed_through(
        self, mock_datastore_handler, mock_s3_client, blob_meta
    ):
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        await mock_datastore_handler.generate_presigned_get_url(
            blob_meta, expires_in=60
        )

        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert kwargs["ExpiresIn"] == 60


class TestPresignedUpload:
    """The presigned PUT that lets a browser push bytes straight into S3.

    The returned key is the contract: ``/upload/complete`` records a location
    derived from the same reconstruction, so a key that disagrees with what was
    signed means the catalogue points at bytes that are not there.
    """

    @pytest.fixture
    def pending_meta(self) -> WorkspaceObjectMeta:
        return WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="upload-abc123",
            structure=DataStructure.UNSTRUCTURED,
            title="Uploaded doc",
            source="user-upload",
            mime_type="text/markdown",
        )

    @pytest.mark.asyncio
    async def test_signs_the_reconstructed_key(
        self, mock_datastore_handler, mock_s3_client, pending_meta
    ):
        """There is no stored location yet — the object does not exist — so the
        key can only come from reconstruction."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        url, key = await mock_datastore_handler.generate_presigned_put_url(pending_meta)

        assert url == "https://signed"
        assert key == "test-prefix/ws-1/user-upload/upload-abc123.md"
        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert kwargs["Params"]["Bucket"] == "test-bucket"
        assert kwargs["Params"]["Key"] == key

    @pytest.mark.asyncio
    async def test_the_signed_key_matches_the_recorded_location(
        self, mock_datastore_handler, mock_s3_client, pending_meta
    ):
        """``/upload/complete`` records ``get_location``, which must name the key
        the bytes were signed into — the two derivations have to agree."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        _, key = await mock_datastore_handler.generate_presigned_put_url(pending_meta)

        assert mock_datastore_handler.get_location(pending_meta) == (
            f"s3://test-bucket/{key}"
        )

    @pytest.mark.asyncio
    async def test_binds_the_content_type(
        self, mock_datastore_handler, mock_s3_client, pending_meta
    ):
        """Signed, so the client must send the type it declared."""
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        await mock_datastore_handler.generate_presigned_put_url(
            pending_meta, content_type="text/markdown"
        )

        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert kwargs["Params"]["ContentType"] == "text/markdown"

    @pytest.mark.asyncio
    async def test_expiry_is_passed_through(
        self, mock_datastore_handler, mock_s3_client, pending_meta
    ):
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        await mock_datastore_handler.generate_presigned_put_url(
            pending_meta, expires_in=120
        )

        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert kwargs["ExpiresIn"] == 120

    @pytest.mark.asyncio
    async def test_signs_the_stored_location_when_one_is_set(
        self, mock_datastore_handler, mock_s3_client, pending_meta
    ):
        """The upload service records the location before signing, so the PUT
        must sign that key — not a second reconstruction that merely agrees
        with it today."""
        pending_meta.location = (
            "s3://test-bucket/test-prefix/ws-1/user-upload/recorded-key.md"
        )
        mock_s3_client.generate_presigned_url = AsyncMock(return_value="https://signed")

        _, key = await mock_datastore_handler.generate_presigned_put_url(pending_meta)

        assert key == "test-prefix/ws-1/user-upload/recorded-key.md"
        _, kwargs = mock_s3_client.generate_presigned_url.call_args
        assert kwargs["Params"]["Key"] == key


class TestContentLength:
    """The HEAD that proves an upload arrived and says how big it is.

    ``/upload/complete`` takes no size from the client, so this is the only
    source of the byte count the catalogue records.
    """

    @pytest.fixture
    def uploaded_meta(self) -> WorkspaceObjectMeta:
        return WorkspaceObjectMeta(
            workspace_id="ws-1",
            id="upload-abc123",
            structure=DataStructure.BLOB,
            title="Scene",
            source="user-upload",
            mime_type="image/tiff",
            location="s3://test-bucket/test-prefix/ws-1/user-upload/upload-abc123.tif",
        )

    @pytest.mark.asyncio
    async def test_reports_the_stored_objects_size(
        self, mock_datastore_handler, mock_s3_client, uploaded_meta
    ):
        mock_s3_client.head_object = AsyncMock(return_value={"ContentLength": 4096})

        assert await mock_datastore_handler.content_length(uploaded_meta) == 4096

    @pytest.mark.asyncio
    async def test_heads_the_stored_location(
        self, mock_datastore_handler, mock_s3_client, uploaded_meta
    ):
        mock_s3_client.head_object = AsyncMock(return_value={"ContentLength": 1})

        await mock_datastore_handler.content_length(uploaded_meta)

        mock_s3_client.head_object.assert_called_once_with(
            Bucket="test-bucket",
            Key="test-prefix/ws-1/user-upload/upload-abc123.tif",
        )

    @pytest.mark.asyncio
    async def test_a_missing_object_is_none(
        self, mock_datastore_handler, mock_s3_client, uploaded_meta
    ):
        from botocore.exceptions import ClientError  # noqa: PLC0415

        mock_s3_client.exceptions.ClientError = ClientError
        mock_s3_client.head_object = AsyncMock(
            side_effect=ClientError({"Error": {"Code": "404"}}, "HeadObject")
        )

        assert await mock_datastore_handler.content_length(uploaded_meta) is None

    @pytest.mark.asyncio
    async def test_other_storage_errors_propagate(
        self, mock_datastore_handler, mock_s3_client, uploaded_meta
    ):
        """A 403 is not "not uploaded yet" — reporting it as None would tell the
        client to re-upload when the fault is xylem's credentials."""
        from botocore.exceptions import ClientError  # noqa: PLC0415

        mock_s3_client.exceptions.ClientError = ClientError
        mock_s3_client.head_object = AsyncMock(
            side_effect=ClientError({"Error": {"Code": "403"}}, "HeadObject")
        )

        with pytest.raises(ClientError):
            await mock_datastore_handler.content_length(uploaded_meta)

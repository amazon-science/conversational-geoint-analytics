"""S3-backed object storage handler.

Reads of an object's bytes (``get``, ``get_raw``, the download ``exists``
check) sign with the owning workspace's read credentials via
``workspace_s3_client`` (the platform role while
``FANGORN_STORAGE_SCOPED_CREDENTIALS`` is off). The owner is the object's own
``workspace_id`` — the catalogue row's key, never request input. Writes,
deletes, presigning and the upload HEAD (``content_length``) stay on the
platform role: the scoped credentials are read-only.
"""

import posixpath
import re

from fangorn.heartwood.aws import (
    aws_client,
    multipart_upload_bytes,
    workspace_s3_client,
)
from fangorn.heartwood.logging import logger
from fangorn.xylem.domain.interfaces import ObjectHandler
from fangorn.xylem.domain.models import ALLOWED_OBJECT_TYPES, WorkspaceObjectMeta
from fangorn.xylem.domain.services.location_validation import check_workspace_location

# Everything outside this set is collapsed to "_" in a download filename. The
# name reaches the browser through ``Content-Disposition``, so a quote or a
# newline in it would break out of the header's quoted-string rather than just
# looking odd in the Save dialog.
_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def safe_download_filename(name: str, *, fallback: str = "download") -> str:
    """Return ``name`` reduced to characters safe in a header and a filesystem.

    Separators are dropped by taking the last path segment *before* collapsing
    the rest — collapsing first would turn ``../../x`` into ``_.._x``, keeping
    the traversal pattern while looking sanitized. Leading dots and underscores
    go too, so a name cannot arrive as a hidden file on the client.
    """
    basename = re.split(r"[\\/]", name)[-1]
    collapsed = _UNSAFE_FILENAME_CHARS.sub("_", basename).lstrip("._")
    return collapsed or fallback


class S3ObjectHandler(ObjectHandler):
    """S3-backed object storage handler."""

    def __init__(
        self,
        bucket: str,
        prefix: str = "",
        meta_prefix: str = "xylem",
    ):
        """Initialize S3 object handler.

        Args:
            bucket: S3 bucket name
            prefix: S3 key prefix
            meta_prefix: Prefix for metadata keys
        """
        self.bucket = bucket
        self.prefix = prefix.rstrip("/")
        self.meta_prefix = meta_prefix

    @staticmethod
    def _default_ext(dataset: WorkspaceObjectMeta) -> str:
        """Return the default file extension based on structure / type.

        For non-structured objects (UNSTRUCTURED / BLOB), derives the extension
        from ``mime_type`` when available.  Structured objects always use
        ``.parquet``.

        MIME parameters are stripped before guessing. STAC assets declare types
        like ``image/tiff; application=geotiff``, for which
        ``guess_extension`` returns ``None`` — so without stripping, a GeoTIFF
        written as ``.tiff`` by the roots-side writer would be reconstructed
        here as ``.bin``. This must stay in step with
        ``fangorn.roots.core.storage.parquet._extension_for_mime``, which does the
        same strip when *writing* the key.
        """
        import mimetypes  # noqa: PLC0415

        from fangorn.heartwood.enums import DataStructure  # noqa: PLC0415

        structure = getattr(dataset, "structure", None)

        if structure in (DataStructure.UNSTRUCTURED, DataStructure.BLOB):
            mime = getattr(dataset, "mime_type", None)
            if mime:
                base = mime.split(";", 1)[0].strip()
                return mimetypes.guess_extension(base) or ".bin"
            return ".bin"

        return ".parquet"

    def _key_from_location(self, dataset: WorkspaceObjectMeta) -> str | None:
        """Return the S3 key from the stored ``location``, if usable.

        ``location`` is written by the server that created the object and is
        the authoritative record of where the bytes actually are. Key
        *reconstruction* is a second, independent derivation that has to agree
        with the writer's — and when it silently disagrees, ``delete_object``
        still reports success (S3 deletes are idempotent and do not 404), so
        the metadata row is removed while the real object is orphaned with
        nothing left pointing at it.

        Returns ``None`` when there is no location, it is not an ``s3://`` URI,
        or it falls outside this handler's bucket/prefix or the object's own
        workspace namespace — so callers fall back to reconstruction, which is
        always built from the object's workspace. The scope check is
        defense-in-depth against malformed or tampered metadata; it mirrors
        ``get_raw``.
        """
        location = getattr(dataset, "location", None)
        if not location or not location.startswith("s3://"):
            return None

        parts = location[5:].split("/", 1)
        if len(parts) != 2:
            return None
        bucket, key = parts

        if (
            bucket != self.bucket
            or (self.prefix and not key.startswith(self.prefix + "/"))
            or not check_workspace_location(
                location,
                expected_bucket=self.bucket,
                workspace_id=dataset.workspace_id,
                data_prefix=self.prefix,
            )
        ):
            logger.warning(
                "Stored location outside expected scope, "
                "falling back to key reconstruction",
                dataset_id=dataset.id,
                workspace_id=dataset.workspace_id,
                location=location,
                expected_bucket=self.bucket,
            )
            return None

        return key

    def _build_key(
        self, dataset: WorkspaceObjectMeta, file_ext: str | None = None
    ) -> str:
        """Generate an S3 key for a Dataset with an optional file extension override.

        For non-structured types (UNSTRUCTURED/BLOB), derives the extension
        from mime_type if available.

        Args:
            dataset: Dataset metadata
            file_ext: File extension starting with '.'. Defaults to None.

        Returns:
            S3 key string
        """
        if not file_ext:
            file_ext = self._default_ext(dataset)

        workspace_path = f"{dataset.workspace_id}/{dataset.source}"
        key = dataset.id + file_ext

        if self.prefix:
            s3key = self.prefix + "/" + workspace_path + "/" + key
        else:
            s3key = workspace_path + "/" + key

        return s3key

    def _write_metadata(self, obj: "DatasetObject") -> dict:  # noqa: F821
        meta = obj.meta.model_dump(
            exclude_none=True,
            exclude_unset=True,
            exclude_defaults=True,
            include=[
                "id",
                "workspace_id",
                "source",
            ],
        )
        s3_meta = {f"{self.meta_prefix}-{k}": v for k, v in meta.items()}
        return s3_meta

    def _read_metadata(self, meta: dict) -> dict:
        filtered_meta = {
            k: v for k, v in meta.items() if k.startswith(self.meta_prefix)
        }
        meta_prefix_removed = {
            k.replace(f"{self.meta_prefix}-", ""): v for k, v in filtered_meta.items()
        }
        return meta_prefix_removed

    async def get(self, dataset: WorkspaceObjectMeta) -> ALLOWED_OBJECT_TYPES | None:
        """Retrieve a dataset object from S3.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            The dataset object (FeatureCollection or GeoDataFrame)

        Raises:
            ScopedStorageUnavailableError: If scoped credentials are on and the
                owning workspace's cannot be issued.
        """
        # Import here to avoid circular imports
        from fangorn.xylem.domain.objects import DatasetObjectFactory  # noqa: PLC0415

        async with workspace_s3_client(dataset.workspace_id) as s3:
            s3key = self._build_key(dataset=dataset)
            logger.trace(f"reading bytes for {self.bucket=} and {s3key=}")
            response = await s3.get_object(Bucket=self.bucket, Key=s3key)
            body = await response["Body"].read()
            logger.trace(
                "Reading data",
                structure=dataset.structure,
                workspace_id=dataset.workspace_id,
                id=dataset.id,
            )
            data = DatasetObjectFactory.read(
                dataset.structure, body, is_spatial=dataset.is_spatial
            )

        return data

    @staticmethod
    def _content_type(meta: WorkspaceObjectMeta) -> str:
        """Derive the S3 ContentType from object metadata.

        Prefers explicit ``mime_type``; falls back to parquet for structured
        objects and ``application/octet-stream`` for everything else.
        """
        if meta.mime_type:
            return meta.mime_type

        from fangorn.heartwood.enums import DataStructure  # noqa: PLC0415

        structure = getattr(meta, "structure", None)
        if structure == DataStructure.STRUCTURED:
            return "application/vnd.apache.parquet"
        return "application/octet-stream"

    async def put(self, obj: "DatasetObject") -> None:  # noqa: F821
        """Store a dataset object in S3.

        Args:
            obj: The dataset object to store
        """
        async with aws_client("s3") as s3:
            logger.trace("writing bytes")
            body = obj.write()
            data_size_mb = len(body) / (1024 * 1024)
            logger.trace(f"Writing data of size {data_size_mb}MB")
            content_type = self._content_type(obj.meta)
            if data_size_mb > 100:
                logger.warning(
                    "Large object detected. Creating multipart upload",
                    structure=getattr(obj.meta, "structure", None),
                    workspace_id=obj.meta.workspace_id,
                    key=obj.meta.id,
                    size_mb=data_size_mb,
                )
                await multipart_upload_bytes(
                    s3,
                    bucket=self.bucket,
                    key=self._build_key(obj.meta),
                    body=body,
                    content_type=content_type,
                    metadata=self._write_metadata(obj),
                )
            else:
                key = self._build_key(obj.meta)
                body = obj.write()
                metadata = self._write_metadata(obj)
                logger.debug(
                    f"S3 put_object: bucket={self.bucket}, key={key}, "
                    f"body_size={len(body)}, content_type={content_type}, "
                    f"metadata={metadata}"
                )
                await s3.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=body,
                    ContentType=content_type,
                    Metadata=metadata,
                )
        obj.meta.location = self.get_location(obj.meta)

    async def exists(self, dataset: WorkspaceObjectMeta) -> bool:
        """Check if a dataset exists in S3.

        Args:
            dataset: Dataset metadata

        Returns:
            True if the dataset exists

        Raises:
            ScopedStorageUnavailableError: If scoped credentials are on and the
                owning workspace's cannot be issued.
        """
        # Same authoritative-location rule as delete/get_raw: reconstruction
        # would report a BLOB as missing whenever the extension disagrees, and
        # a False here makes the catalogue mark the dataset expired.
        s3key = self._key_from_location(dataset) or self._build_key(dataset)
        async with workspace_s3_client(dataset.workspace_id) as s3:
            try:
                await s3.head_object(Bucket=self.bucket, Key=s3key)
            except s3.exceptions.ClientError as e:
                if e.response["Error"]["Code"] == "404":
                    return False
                else:
                    raise e
        return True

    async def content_length(self, dataset: WorkspaceObjectMeta) -> int | None:
        """Byte size of the stored object, or None if it is not in storage.

        Same authoritative-location rule as ``exists`` — it is the same HEAD,
        just keeping the answer ``exists`` throws away. It runs in the upload
        flow, so it stays on the platform role.

        Args:
            dataset: Dataset metadata

        Returns:
            Size in bytes, or None if the object does not exist
        """
        s3key = self._key_from_location(dataset) or self._build_key(dataset)
        async with aws_client("s3") as s3:
            try:
                response = await s3.head_object(Bucket=self.bucket, Key=s3key)
            except s3.exceptions.ClientError as e:
                if e.response["Error"]["Code"] == "404":
                    return None
                raise
        return response["ContentLength"]

    async def delete(self, dataset: WorkspaceObjectMeta) -> bool:
        """Delete a dataset from S3.

        Prefers the stored ``location`` over key reconstruction. S3 reports a
        delete of a nonexistent key as a success, so deleting a wrongly-derived
        key would look fine while orphaning the real object *and* letting the
        caller drop the metadata row that held the only pointer to it.

        Args:
            dataset: Dataset metadata

        Returns:
            True if deleted
        """
        s3key = self._key_from_location(dataset) or self._build_key(dataset)

        async with aws_client("s3") as s3:
            await s3.delete_object(Bucket=self.bucket, Key=s3key)
            return True

    async def get_raw(self, dataset: WorkspaceObjectMeta) -> bytes | None:
        """Retrieve raw bytes from S3 without deserialization.

        Used for DOCUMENT type objects where content is returned as-is.
        Prefers the stored location URI (written by the originating server)
        over key reconstruction, which can fail when mime_type metadata
        is missing (e.g., roots-platform-artifacts writes .html but metadata lacks
        mime_type, so _build_key falls back to .bin).

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            Raw bytes or None if not found

        Raises:
            ScopedStorageUnavailableError: If scoped credentials are on and the
                owning workspace's cannot be issued.
        """
        async with workspace_s3_client(dataset.workspace_id) as s3:
            located_key = self._key_from_location(dataset)
            if located_key:
                try:
                    response = await s3.get_object(Bucket=self.bucket, Key=located_key)
                    return await response["Body"].read()
                except Exception:
                    logger.debug(
                        "Failed to read from stored location, falling back to key",
                        dataset_id=dataset.id,
                        location=dataset.location,
                    )

            s3key = self._build_key(dataset=dataset)
            try:
                response = await s3.get_object(Bucket=self.bucket, Key=s3key)
                return await response["Body"].read()
            except Exception:
                logger.warning(
                    "Failed to get raw object",
                    dataset_id=dataset.id,
                    workspace_id=dataset.workspace_id,
                )
                return None

    async def generate_presigned_put_url(
        self,
        dataset: WorkspaceObjectMeta,
        content_type: str = "application/octet-stream",
        expires_in: int = 3600,
    ) -> tuple[str, str]:
        """Generate a presigned PUT URL for direct client upload.

        Signs the stored ``location`` in preference to a reconstructed key —
        the rule ``delete``, ``exists`` and ``generate_presigned_get_url``
        already follow. The upload service records the location before signing,
        so the key the bytes land under and the key the catalogue points at are
        one derivation, not two that happen to agree.

        Args:
            dataset: Dataset metadata (location, else used to derive the key)
            content_type: MIME type of the content to upload
            expires_in: URL expiry in seconds (default 1 hour)

        Returns:
            Tuple of (presigned_url, s3_key)
        """
        s3key = self._key_from_location(dataset) or self._build_key(dataset)
        async with aws_client("s3") as s3:
            url = await s3.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": s3key,
                    "ContentType": content_type,
                },
                ExpiresIn=expires_in,
            )

        # The URL is a bearer credential to *write* these bytes, so this is the
        # step most worth a record; log the key, never it. Mirrors the debug at
        # the end of generate_presigned_get_url.
        logger.debug(
            "Presigned an upload",
            dataset_id=dataset.id,
            workspace_id=dataset.workspace_id,
            key=s3key,
            content_type=content_type,
            expires_in=expires_in,
        )
        return url, s3key

    async def generate_presigned_get_url(
        self,
        dataset: WorkspaceObjectMeta,
        *,
        filename: str | None = None,
        expires_in: int = 900,
    ) -> tuple[str, str]:
        """Generate a presigned GET URL for direct client download.

        Signs the *stored* ``location`` in preference to a reconstructed key,
        for the same reason ``delete`` and ``exists`` do: reconstruction is an
        independent second derivation of the key, and for a BLOB it disagrees
        with the writer's whenever ``mime_type`` is absent or unguessable. A
        URL signed for the wrong key is not an error the caller can see — S3
        answers the browser with an opaque NoSuchKey XML body.

        ``ResponseContentDisposition`` is signed into the URL so the browser
        saves the bytes under a meaningful name instead of rendering them (or
        naming the file after the object id). ``ResponseContentType`` likewise
        overrides whatever content type the object was written with.

        Args:
            dataset: Dataset metadata identifying the object
            filename: Name to suggest to the browser. Defaults to the key's
                basename. Sanitized regardless of origin — the caller's value
                typically derives from a user-supplied title.
            expires_in: URL lifetime in seconds (default 15 minutes)

        Returns:
            Tuple of (presigned_url, filename_offered_to_the_browser)
        """
        s3key = self._key_from_location(dataset) or self._build_key(dataset)
        download_name = safe_download_filename(
            filename or posixpath.basename(s3key),
            fallback=safe_download_filename(dataset.id),
        )

        params: dict[str, str] = {
            "Bucket": self.bucket,
            "Key": s3key,
            "ResponseContentDisposition": (f'attachment; filename="{download_name}"'),
        }
        mime_type = getattr(dataset, "mime_type", None)
        if mime_type:
            params["ResponseContentType"] = mime_type

        async with aws_client("s3") as s3:
            url = await s3.generate_presigned_url(
                "get_object",
                Params=params,
                ExpiresIn=expires_in,
            )

        # The URL is a bearer credential for these bytes; log the key, never it.
        logger.debug(
            "Presigned a download",
            dataset_id=dataset.id,
            workspace_id=dataset.workspace_id,
            key=s3key,
            expires_in=expires_in,
        )
        return url, download_name

    def get_location(
        self,
        dataset: WorkspaceObjectMeta,
        file_ext: str | None = None,
        *args,
        **kwargs,
    ) -> str:
        """Get the S3 location for a dataset.

        Args:
            dataset: Dataset metadata
            file_ext: File extension override. Defaults to None.

        Returns:
            S3 URI string
        """
        return f"s3://{self.bucket}/{self._build_key(dataset, file_ext=file_ext)}"

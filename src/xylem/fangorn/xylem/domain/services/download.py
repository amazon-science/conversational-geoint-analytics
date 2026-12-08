"""Presigned direct-download minting for catalogued objects.

Hands a client a time-limited URL into object storage rather than streaming the
bytes through the application tier — the point of signing a URL instead of
proxying a GeoTIFF. The minted URL carries its own authorization, so it is a
credential: it is never logged, persisted, or returned to a caller whose access
decision has not already been made.
"""

from __future__ import annotations

import posixpath
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field

from fangorn.heartwood.enums import DataStructure, TableFormat
from fangorn.xylem.domain.exceptions import (
    ObjectExpiredException,
    ObjectNotDownloadableException,
    ObjectNotFoundException,
)
from fangorn.xylem.domain.interfaces import ObjectHandler
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.location_validation import validate_stored_location


class PresignedDownload(BaseModel, frozen=True):
    """A minted download credential (typed result across the boundary)."""

    url: str = Field(description="Presigned GET URL — expires, treat as a secret")
    filename: str = Field(description="Name the browser will save the file under")
    expires_at: datetime = Field(description="When the URL stops working (UTC)")
    expires_in: int = Field(description="URL lifetime in seconds")


class DownloadUrlService:
    """Mints presigned downloads for objects that have one file to serve.

    The caller owns authorization — a Warden grant check on an object looked up
    in the caller's workspace — and has already resolved the object's metadata.
    This service only refuses on the object's own shape and state, then signs.
    """

    def __init__(self, handler: ObjectHandler, *, ttl_seconds: int):
        """Initialize the download URL service.

        Args:
            handler: Object storage handler (S3)
            ttl_seconds: Lifetime of a minted URL. Required rather than
                defaulted so the only default lives in ``XylemConfig`` — a
                second one here could quietly diverge from the configured value.
        """
        self._handler = handler
        self._ttl_seconds = ttl_seconds

    async def mint(
        self,
        object_id: str,
        meta: WorkspaceObjectMeta,
        *,
        expires_in: int | None = None,
    ) -> PresignedDownload:
        """Mint a presigned download for an already-authorized object.

        ``validate_stored_location`` runs against the object's *owning*
        workspace rather than the caller's, because a cross-workspace read is
        legitimate once the caller's grant covers it. It is defense-in-depth
        against malformed or tampered metadata, not the access decision: this is
        the step that mints a credential, so it is the wrong place to assume the
        stored location is sane.

        Args:
            object_id: Identifier the caller asked for, used in messages
            meta: Already-resolved metadata for that object
            expires_in: Override for the configured TTL

        Returns:
            The signed URL, the name offered to the browser, and its expiry.

        Raises:
            ObjectNotDownloadableException: Storage layout has no single file.
            ObjectExpiredException: Object's data has expired.
            ObjectNotFoundException: Object has no stored bytes, or is
                catalogued but its bytes are not in storage.
            ObjectLocationDeniedException: Stored location escapes its
                workspace namespace.
        """
        self._reject_undownloadable(object_id, meta)

        if getattr(meta, "data_expired", False):
            raise ObjectExpiredException(f"Object {object_id} has expired")

        if not meta.location:
            raise ObjectNotFoundException(
                f"Object {object_id} has no stored bytes to download"
            )

        validate_stored_location(
            meta,
            expected_bucket=self._handler.bucket,
            data_prefix=self._handler.prefix,
        )

        # One HEAD before signing. Without it a catalogued-but-missing object
        # still yields a 200 and a working-looking URL, and the failure surfaces
        # in the browser as S3's NoSuchKey XML — which the user cannot act on
        # and the UI cannot catch.
        if not await self._handler.exists(meta):
            raise ObjectNotFoundException(
                f"Object {object_id} is catalogued but its bytes are not in storage"
            )

        ttl = expires_in if expires_in is not None else self._ttl_seconds
        url, filename = await self._handler.generate_presigned_get_url(
            meta,
            filename=self._suggest_filename(meta),
            expires_in=ttl,
        )

        return PresignedDownload(
            url=url,
            filename=filename,
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl),
            expires_in=ttl,
        )

    @staticmethod
    def _reject_undownloadable(object_id: str, meta: WorkspaceObjectMeta) -> None:
        """Refuse an object whose storage layout has no single downloadable file.

        An Iceberg table is a manifest plus a tree of data files, so there is no
        one object to sign — a URL for ``location`` would hand the browser the
        table directory, not the data.

        The check requires STRUCTURED as well as ICEBERG, and the conjunction is
        load-bearing: ``DatasetMetadata.table_format`` *defaults* to ICEBERG, so
        a BLOB written by anything that did not explicitly clear it carries the
        format of a table it cannot be (see the note in ``upload.py``'s complete
        handler). Keying on the format alone would refuse to download exactly
        the binaries this path exists to serve — and it would look like a
        deliberate refusal, not a bug.
        """
        is_iceberg_table = (
            getattr(meta, "structure", None) is DataStructure.STRUCTURED
            and getattr(meta, "table_format", None) is TableFormat.ICEBERG
        )
        if not is_iceberg_table:
            return
        raise ObjectNotDownloadableException(
            f"Object {object_id} is an Iceberg table, which is a set of data "
            "files rather than one file, so it has no direct download. Query it "
            "instead, or export a snapshot first."
        )

    @staticmethod
    def _suggest_filename(meta: WorkspaceObjectMeta) -> str | None:
        """Suggest ``<title><ext>`` for the browser's Save dialog.

        Returns None to let the storage layer fall back to the key's basename —
        which is the object id and therefore always safe, just unfriendly. The
        extension comes from the stored key rather than the mime type so the
        name matches the bytes actually being served, and is only appended when
        the title does not already end in it (titles like "scene.tif" are
        common).
        """
        title = (getattr(meta, "title", None) or "").strip()
        if not title:
            return None

        location = getattr(meta, "location", None) or ""
        ext = posixpath.splitext(location)[1]
        if ext and not title.lower().endswith(ext.lower()):
            return f"{title}{ext}"
        return title

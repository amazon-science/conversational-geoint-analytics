"""Presigned direct upload — a catalogue producer that writes its own bytes.

The mirror image of ``download.py``: a client PUTs its bytes straight into
object storage against a time-limited signed URL, rather than streaming them
through the application tier. The minted URL carries its own authorization, so
it is a credential — and a *write* credential, which is the stronger case of the
two: it is never logged, persisted, or returned to a caller whose access
decision has not already been made.

An upload is just another producer, so it uses the catalogue's object lifecycle
rather than its own. ``presign`` declares a ``WorkspaceObject`` and opens it
through ``ObjectCatalogueService.create_pending``; ``complete`` closes it
through ``ObjectCatalogueService.complete``. What is left here is upload's own
two concerns: signing the URL, and confirming the bytes arrived.

The close is guarded under the object's row lock by the catalogue, so two racing
``complete`` calls resolve to exactly one winner. An upload past its completion
deadline is refused by the clock. Nothing sweeps such an object to EXPIRED in
the background — xylem runs no lifespan loops; maintenance is admin-triggered —
so ``catalogue.expire_pending`` is the transition an admin trigger would use.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field

from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ObjectProvenance, WorkspaceObject, WorkspaceRef
from fangorn.xylem.domain.exceptions import (
    ObjectNotFoundException,
    ObjectNotPendingException,
    UploadNotCompletableException,
    UploadNotReceivedException,
)
from fangorn.xylem.domain.interfaces import ObjectHandler
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService

USER_UPLOAD_SOURCE = "user-upload"
"""Provenance of every object created through presigned upload.

Fixed server-side rather than accepted from the request. It is a segment of the
storage key and the marker ``complete`` uses to recognise an upload, so a client able to choose it could both steer the key and make an
unrelated object look completable.
"""


class PresignedUpload(BaseModel, frozen=True):
    """A minted upload credential and the object it will fill."""

    url: str = Field(description="Presigned PUT URL — expires, treat as a secret")
    key: str = Field(description="Storage key the bytes will land under")
    expires_at: datetime = Field(description="When the URL stops working (UTC)")
    expires_in: int = Field(description="URL lifetime in seconds")
    ref: WorkspaceRef = Field(description="The PENDING object the upload fills")


class UploadService:
    """Signs upload URLs and confirms the bytes landed.

    Everything about the object itself — opening it, closing it, expiring it,
    projecting a ref from it — belongs to the catalogue, so that an uploaded
    object is catalogued exactly like any other producer's output.
    """

    def __init__(
        self,
        handler: ObjectHandler,
        catalogue: ObjectCatalogueService,
        *,
        ttl_seconds: int,
        grace_seconds: int,
    ):
        """Initialize the upload service.

        Args:
            handler: Object storage handler, for signing and for the HEAD that
                confirms an upload arrived
            catalogue: The object lifecycle this producer writes through
            ttl_seconds: Lifetime of a minted upload URL. Required, like
                ``DownloadUrlService``'s, so the only default lives in
                ``XylemConfig``.
            grace_seconds: How long past URL expiry a PENDING upload may still
                be completed before it is treated as abandoned.
        """
        self._handler = handler
        self._catalogue = catalogue
        self._ttl_seconds = ttl_seconds
        self._grace_seconds = grace_seconds

    async def presign(
        self,
        *,
        workspace_id: str,
        title: str,
        mime_type: str,
        structure: DataStructure,
        description: str = "",
        language: str | None = None,
    ) -> PresignedUpload:
        """Open a PENDING object and mint the URL that fills it.

        The catalogue resolves and stores the object's location, and that stored
        location is what gets signed — so the key the bytes land under and the
        key the catalogue points at are one derivation, not two that happen to
        agree.

        A signing failure after the object is open leaves a PENDING object with
        no URL ever handed out. That is the safe way round: the catalogue row is
        the record of intent, and an object nobody can fill is inert — it can
        never be completed — where a URL for an object nobody knows about would
        land bytes the catalogue does not point at.

        Args:
            workspace_id: The caller's workspace, from its request context
            title: Human-readable title
            mime_type: Content type the client must send; bound into the URL
            structure: Data structure of the upload
            description: Description of the content
            language: Syntax language, for code documents

        Returns:
            The URL, the key, its expiry, and a ref to the PENDING object.
        """
        declaration = WorkspaceObject(
            id=f"upload-{uuid.uuid4().hex[:12]}",
            workspace_id=workspace_id,
            title=title,
            description=description,
            structure=structure,
            mime_type=mime_type,
            table_format=self.table_format_for(structure),
            language=language,
            # Left empty on purpose: the catalogue derives and stores the key,
            # so storage layout is decided once, by the layer that owns it.
            location="",
            status=DatasetStatus.PENDING,
            size=0,
            provenance=ObjectProvenance(source=USER_UPLOAD_SOURCE),
        )

        meta = await self._catalogue.create_pending(workspace_id, declaration)

        url, key = await self._handler.generate_presigned_put_url(
            dataset=meta,
            content_type=mime_type,
            expires_in=self._ttl_seconds,
        )

        return PresignedUpload(
            url=url,
            key=key,
            expires_at=datetime.now(UTC) + timedelta(seconds=self._ttl_seconds),
            expires_in=self._ttl_seconds,
            ref=self._catalogue.ref_for(meta),
        )

    async def complete(self, *, workspace_id: str, object_id: str) -> WorkspaceRef:
        """Close a pending upload once its bytes have landed.

        Reads and HEADs without holding a lock — a row lock held across an S3
        call would stall every other writer on that row for a network round trip
        — and the catalogue re-checks the state under the lock before writing.
        The size recorded is the one storage reports, not a client's claim.

        Args:
            workspace_id: The caller's workspace, from its request context
            object_id: Id from the presign response's ref

        Returns:
            A ref to the now-COMPLETE object.

        Raises:
            ObjectNotFoundException: No such object in this workspace.
            UploadNotCompletableException: The object is not a pending upload —
                not an upload at all, already closed, or past its deadline.
            UploadNotReceivedException: The bytes are not in storage yet. The
                object is left PENDING, so the caller can upload and retry.
        """
        meta = await self._catalogue.get_meta(workspace_id, object_id)
        if meta is None or meta.workspace_id != workspace_id:
            raise ObjectNotFoundException(f"Upload '{object_id}' not found")

        self._require_pending_upload(meta)

        size = await self._handler.content_length(meta)
        if size is None:
            raise UploadNotReceivedException(
                f"Upload '{object_id}' has no bytes in storage yet. PUT the file "
                "to its presigned URL, then complete it."
            )

        try:
            updated = await self._catalogue.complete(
                workspace_id, object_id, size=size, require_pending=True
            )
        except ObjectNotPendingException as e:
            # Lost a race with another completion or an expiry between the read
            # above and the lock. Reported as upload's own refusal so the route
            # maps one exception type to its 409.
            raise UploadNotCompletableException(str(e)) from e

        if updated is None:
            raise ObjectNotFoundException(f"Upload '{object_id}' not found")

        logger.info(
            "Completed upload",
            object_id=object_id,
            workspace_id=workspace_id,
            structure=updated.structure.value,
            size=size,
        )
        return self._catalogue.ref_for(updated)

    def _require_pending_upload(self, meta: WorkspaceObjectMeta) -> None:
        """Refuse anything but a user upload still inside its completion window.

        The deadline is checked against the clock here, so it holds whether or
        not anything has since moved the object to EXPIRED.
        """
        if meta.source != USER_UPLOAD_SOURCE:
            raise UploadNotCompletableException(
                f"Object '{meta.id}' is not an upload and cannot be completed"
            )
        if meta.status != DatasetStatus.PENDING:
            raise UploadNotCompletableException(
                f"Upload '{meta.id}' is {meta.status.value}, not pending, and "
                "cannot be completed"
            )
        created = datetime.fromisoformat(meta.created_at)
        if created < self._completion_deadline_cutoff(datetime.now(UTC)):
            raise UploadNotCompletableException(
                f"Upload '{meta.id}' expired before it was completed. Presign a "
                "new upload."
            )

    def _completion_deadline_cutoff(self, now: datetime) -> datetime:
        """Uploads opened before this instant are past their deadline."""
        return now - timedelta(seconds=self._ttl_seconds + self._grace_seconds)

    @staticmethod
    def table_format_for(structure: DataStructure) -> TableFormat | None:
        """Return the table format an uploaded object should carry.

        A presigned PUT lands exactly ONE object, so an upload is never an
        Iceberg table — there is no manifest, no snapshot and no data/
        directory. Set the format explicitly rather than inheriting
        ``DatasetMetadata``'s ICEBERG default: catalogued as Iceberg, every
        consumer that branches on the format reads the wrong shape. The training
        manifest, for one, rewrites an Iceberg location to ``<location>/data/``
        to reach the parquet under the table
        (roots/mlops/services/job_manifest.py), which for a single uploaded
        parquet is a path that does not exist — the Job then dies with
        FileNotFoundError after exhausting its backoff limit.

        ``table_format`` describes STRUCTURED data only, so unstructured and
        blob uploads carry none at all.
        """
        if structure is DataStructure.STRUCTURED:
            return TableFormat.PARQUET
        return None

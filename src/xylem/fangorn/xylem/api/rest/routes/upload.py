"""HTTP shape for the two-step direct upload to workspace storage.

1. POST /upload/presign — create a PENDING workspace object and a presigned PUT
   that fills it
2. POST /upload/complete — transition that object to COMPLETE, by id alone

The rules live in ``UploadService`` (domain), mirroring how
``DownloadUrlService`` backs the download routes; this module only translates
requests into service calls and the service's refusals into status codes.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceRef
from fangorn.warden.client.fastapi import require_scope
from fangorn.xylem.domain.exceptions import (
    ObjectNotFoundException,
    UploadNotCompletableException,
    UploadNotReceivedException,
)

from ..dependencies import RequestContextDep, UploadServiceDep

router = APIRouter(prefix="/upload", tags=["upload"])


class PresignRequest(BaseModel):
    """Describe the object about to be uploaded — once, here, and only here.

    Unknown fields are refused rather than ignored. Provenance (``source``) is
    fixed server-side, and silently dropping a caller's attempt to set it would
    let the caller believe it had.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="Human-readable title for the object")
    description: str = Field(default="", description="Description of the content")
    mime_type: str = Field(
        description="MIME type of the content; the PUT must send the same one"
    )
    structure: DataStructure = Field(
        default=DataStructure.UNSTRUCTURED,
        description="Data structure (STRUCTURED, UNSTRUCTURED, BLOB)",
    )
    language: str | None = Field(
        default=None, description="Language for code documents"
    )


class PresignResponse(BaseModel):
    """The upload URL and the PENDING object it fills.

    The only response in the upload flow that exposes the storage path.
    """

    upload_url: str = Field(
        description="Presigned PUT URL — expires, treat as a secret"
    )
    expires_in: int = Field(description="URL lifetime in seconds")
    s3_key: str = Field(description="S3 key the bytes will land under")
    ref: WorkspaceRef = Field(description="The PENDING object; complete it by id")


class CompleteRequest(BaseModel):
    """Name the upload to complete — nothing else.

    Everything describing the object was declared at presign and lives on its
    catalogue row, so there is nothing here a caller could re-declare
    differently. Unknown fields are refused rather than ignored, so a caller
    that re-describes the object is told it cannot.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="The ref id from the presign response")


@router.post(
    "/presign",
    response_model=PresignResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def presign_upload(
    request: PresignRequest,
    ctx: RequestContextDep,
    uploads: UploadServiceDep,
) -> PresignResponse:
    """Create a PENDING upload in the caller's workspace and sign its PUT."""
    try:
        minted = await uploads.presign(
            workspace_id=ctx.workspace_id,
            title=request.title,
            mime_type=request.mime_type,
            structure=request.structure,
            description=request.description,
            language=request.language,
        )
    except Exception as e:
        logger.exception(
            "Failed to create presigned upload",
            workspace_id=ctx.workspace_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate upload URL",
        ) from e

    return PresignResponse(
        upload_url=minted.url,
        expires_in=minted.expires_in,
        s3_key=minted.key,
        ref=minted.ref,
    )


@router.post(
    "/complete",
    response_model=WorkspaceRef,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_scope("write"))],
)
async def complete_upload(
    request: CompleteRequest,
    ctx: RequestContextDep,
    uploads: UploadServiceDep,
) -> WorkspaceRef:
    """Transition a pending upload to COMPLETE once its bytes have landed.

    404 when the id names nothing in the caller's workspace; 409 when it names
    something that is not a pending upload, or one whose bytes have not arrived
    yet. None of the refusals touch the row.
    """
    try:
        return await uploads.complete(
            workspace_id=ctx.workspace_id, object_id=request.id
        )
    except ObjectNotFoundException as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except (UploadNotCompletableException, UploadNotReceivedException) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e

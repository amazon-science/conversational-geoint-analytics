"""HTTP shape for presigned direct downloads.

Shared by the dataset and object download routes so the response contract and
the refusal statuses cannot drift between them. The rules themselves live in
``DownloadUrlService`` (domain); this module only translates that service's
refusals into status codes and composes the wire payload.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status
from pydantic import BaseModel, Field

from fangorn.xylem.domain.exceptions import (
    ObjectExpiredException,
    ObjectLocationDeniedException,
    ObjectNotDownloadableException,
    ObjectNotFoundException,
)

if TYPE_CHECKING:
    from fangorn.xylem.domain.services import DownloadUrlService


class DownloadUrlResponse(BaseModel):
    """A time-limited direct-download URL for an object's raw bytes.

    The URL points at object storage, not at Xylem: the bytes never transit the
    application tier, which is the whole point of handing out a signed URL
    rather than streaming a GeoTIFF through the API. It carries its own
    authorization, so it must be treated as a credential — not logged, not
    persisted, not pasted into a shared channel.
    """

    object_id: str
    url: str = Field(description="Presigned GET URL — expires, treat as a secret")
    filename: str = Field(description="Name the browser will save the file under")
    expires_at: datetime = Field(description="When the URL stops working (UTC)")
    expires_in: int = Field(description="URL lifetime in seconds")
    mime_type: str | None = None
    size: int | None = Field(
        default=None, description="Byte count for a BLOB/document, else row count"
    )


async def build_download_url(
    object_id: str,
    meta: Any,
    downloads: DownloadUrlService,
    *,
    expires_in: int | None = None,
) -> DownloadUrlResponse:
    """Mint a presigned download for an already-authorized object.

    The caller owns authorization — a Warden grant check on an object
    looked up in the caller's workspace — and has already resolved ``meta``.

    Raises:
        HTTPException: 404 when the object has expired or its bytes are gone,
            403 when the stored location escapes its workspace namespace,
            415 when the object's storage layout has no single file.
    """
    try:
        minted = await downloads.mint(object_id, meta, expires_in=expires_in)
    except ObjectNotDownloadableException as e:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(e)
        ) from e
    except (ObjectExpiredException, ObjectNotFoundException) as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except ObjectLocationDeniedException as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e

    return DownloadUrlResponse(
        object_id=object_id,
        url=minted.url,
        filename=minted.filename,
        expires_at=minted.expires_at,
        expires_in=minted.expires_in,
        mime_type=getattr(meta, "mime_type", None),
        size=getattr(meta, "size", None),
    )

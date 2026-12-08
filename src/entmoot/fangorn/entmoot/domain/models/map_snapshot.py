"""Map snapshot round trip: the browser's answer to ``ui.snapshot()``.

The sandbox asks the browser watching a chat to capture its map viewport; the
browser posts the picture (or the reason it could not take one) back to
``POST /executions/{id}/map-snapshots/{request_id}``, and the waiting sandbox
call hands it to the model as an image in the same turn.
"""

from __future__ import annotations

import base64
import binascii
from typing import Literal

from pydantic import BaseModel, Field, model_validator

# Decoded image ceiling. The browser downscales to ~800px JPEG (~50-150 KB);
# anything near this cap is not a downscaled snapshot.
MAP_SNAPSHOT_MAX_BYTES = 1_500_000
MAP_SNAPSHOT_ERROR_MAX_CHARS = 500

_MAGIC: dict[str, tuple[bytes, ...]] = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
}

MapSnapshotMediaType = Literal["image/jpeg", "image/png"]


class MapSnapshotSubmission(BaseModel):
    """Body of the browser's reply: an image, or why there is none.

    Exactly one of ``image_base64`` and ``error`` is set. An image must decode,
    stay under :data:`MAP_SNAPSHOT_MAX_BYTES`, and carry the magic bytes of the
    media type it claims, so the model is never handed something that is not
    the picture it asked for.
    """

    image_base64: str | None = Field(
        default=None, description="Base64 of the captured image (no data: prefix)."
    )
    media_type: MapSnapshotMediaType = "image/jpeg"
    width: int | None = Field(default=None, ge=1, le=4096)
    height: int | None = Field(default=None, ge=1, le=4096)
    error: str | None = Field(
        default=None,
        max_length=MAP_SNAPSHOT_ERROR_MAX_CHARS,
        description="Why the browser could not capture the map (e.g. no map open).",
    )

    @model_validator(mode="after")
    def _one_of_image_or_error(self) -> MapSnapshotSubmission:
        if (self.image_base64 is None) == (self.error is None):
            raise ValueError("Set exactly one of `image_base64` and `error`.")
        if self.image_base64 is not None:
            data = self.image_bytes()
            if not data.startswith(_MAGIC[self.media_type]):
                raise ValueError(f"`image_base64` is not a {self.media_type} image.")
        return self

    def image_bytes(self) -> bytes:
        """Decode the image, enforcing the size cap.

        Raises:
            ValueError: The payload is absent, not base64, or too large.
        """
        if self.image_base64 is None:
            raise ValueError("No image in this submission.")
        # Base64 is 4/3 of the decoded size; reject before decoding a huge body.
        if len(self.image_base64) > MAP_SNAPSHOT_MAX_BYTES * 4 // 3 + 4:
            raise ValueError(
                f"Snapshot exceeds {MAP_SNAPSHOT_MAX_BYTES} bytes; downscale it."
            )
        try:
            data = base64.b64decode(self.image_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("`image_base64` is not valid base64.") from exc
        if len(data) > MAP_SNAPSHOT_MAX_BYTES:
            raise ValueError(
                f"Snapshot exceeds {MAP_SNAPSHOT_MAX_BYTES} bytes; downscale it."
            )
        return data


class MapSnapshotAccepted(BaseModel):
    """Response from ``POST /executions/{id}/map-snapshots/{request_id}``."""

    execution_id: str
    request_id: str
    delivered: bool = Field(
        description=(
            "False when another reply of the same kind (image, or error) for "
            "this request arrived first, e.g. two tabs on one chat. The agent "
            "sees the first image; an error only if no image follows."
        )
    )

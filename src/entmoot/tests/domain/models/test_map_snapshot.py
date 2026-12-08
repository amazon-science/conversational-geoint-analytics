"""The browser's reply to ``ui.snapshot()`` is validated before the model sees it."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from fangorn.entmoot.domain.models.map_snapshot import (
    MAP_SNAPSHOT_MAX_BYTES,
    MapSnapshotSubmission,
)

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class TestMapSnapshotSubmission:
    def test_jpeg_image_decodes(self):
        reply = MapSnapshotSubmission(image_base64=_b64(JPEG), width=800, height=500)

        assert reply.image_bytes() == JPEG

    def test_png_image_decodes(self):
        reply = MapSnapshotSubmission(image_base64=_b64(PNG), media_type="image/png")

        assert reply.image_bytes() == PNG

    def test_error_only_is_valid(self):
        reply = MapSnapshotSubmission(error="No map is open.")

        assert reply.image_base64 is None

    @pytest.mark.parametrize(
        "fields",
        [
            {},
            {"image_base64": _b64(JPEG), "error": "both"},
        ],
    )
    def test_exactly_one_of_image_or_error(self, fields):
        with pytest.raises(ValidationError, match="exactly one"):
            MapSnapshotSubmission(**fields)

    def test_rejects_bytes_that_are_not_the_claimed_type(self):
        with pytest.raises(ValidationError, match="not a image/jpeg"):
            MapSnapshotSubmission(image_base64=_b64(PNG))

    def test_rejects_invalid_base64(self):
        with pytest.raises(ValidationError, match="not valid base64"):
            MapSnapshotSubmission(image_base64="not base64!!")

    def test_rejects_oversized_image(self):
        big = JPEG + b"\x00" * MAP_SNAPSHOT_MAX_BYTES

        with pytest.raises(ValidationError, match="exceeds"):
            MapSnapshotSubmission(image_base64=_b64(big))

    def test_rejects_unknown_media_type(self):
        with pytest.raises(ValidationError):
            MapSnapshotSubmission(image_base64=_b64(JPEG), media_type="image/gif")

"""Tests for artifact_type → MIME resolution.

``ARTIFACT_MIME_TYPES`` is the SaveArtifact tool's parameter vocabulary, so
these pin the accepted set (a silently dropped entry would reject content the
agent is instructed to save) and the rejection path for an unknown type.
"""

import pytest
from mcp.shared.exceptions import McpError

from fangorn.roots.platform.artifacts.services.mime import (
    ARTIFACT_MIME_TYPES,
    resolve_mime_type,
)


class TestArtifactMimeTypes:
    def test_all_types_present(self):
        assert set(ARTIFACT_MIME_TYPES) == {"markdown", "html", "code", "svg"}

    @pytest.mark.parametrize(
        ("artifact_type", "mime"),
        [
            ("markdown", "text/markdown"),
            ("html", "text/html"),
            ("code", "text/plain"),
            ("svg", "image/svg+xml"),
        ],
    )
    def test_resolves_each_type(self, artifact_type: str, mime: str):
        assert resolve_mime_type(artifact_type) == mime

    def test_unknown_type_is_a_tool_error_listing_valid_types(self):
        with pytest.raises(McpError, match="Unknown artifact_type"):
            resolve_mime_type("pdf")

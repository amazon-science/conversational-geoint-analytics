"""MIME type resolution for artifact types."""

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import raise_tool_error

# The artifact_type values the SaveArtifact tool accepts, and the MIME type each
# one persists as. Lives with the artifacts server rather than with the shared
# DocumentStorage: it is this tool's parameter vocabulary, not a storage concern.
ARTIFACT_MIME_TYPES: dict[str, str] = {
    "markdown": "text/markdown",
    "html": "text/html",
    "code": "text/plain",
    "svg": "image/svg+xml",
}

# MIME type assumed for an artifact whose metadata records none. GetArtifact
# (render) and UpdateArtifact (re-save) must agree, or an update silently changes
# the artifact's type and S3 key extension.
DEFAULT_ARTIFACT_MIME_TYPE = "text/plain"


def resolve_mime_type(artifact_type: str) -> str:
    """Map artifact type string to MIME type.

    Raises an MCP tool error if the artifact type is unknown.
    """
    mime = ARTIFACT_MIME_TYPES.get(artifact_type)
    if not mime:
        valid = ", ".join(ARTIFACT_MIME_TYPES.keys())
        raise_tool_error(
            f"Unknown artifact_type '{artifact_type}'. Valid types: {valid}",
            ErrorCode.VALIDATION_ERROR,
        )
    return mime

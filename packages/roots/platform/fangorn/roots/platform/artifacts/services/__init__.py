"""Artifact services.

Document persistence itself lives in ``fangorn.roots.core.storage.DocumentStorage``,
shared with every other server that writes text workspace objects.
"""

from fangorn.roots.platform.artifacts.services.mime import (
    ARTIFACT_MIME_TYPES,
    DEFAULT_ARTIFACT_MIME_TYPE,
    resolve_mime_type,
)
from fangorn.roots.platform.artifacts.services.ownership import is_workspace_artifact

__all__ = [
    "ARTIFACT_MIME_TYPES",
    "DEFAULT_ARTIFACT_MIME_TYPE",
    "is_workspace_artifact",
    "resolve_mime_type",
]

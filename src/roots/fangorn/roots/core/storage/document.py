"""S3 storage service for document workspace objects.

Parallel to DatasetStorage but for text blobs (markdown, code, HTML, SVG)
instead of parquet DataFrames. Writes UTF-8 content directly to S3 and
returns WorkspaceObject for gateway registration.

Shared across servers: roots-platform-artifacts persists agent-authored reports,
roots-geospatial-geoprocessing persists rendered SVG documents.
"""

from __future__ import annotations

import mimetypes
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fangorn.heartwood.aws import aws_client, workspace_s3_client
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ObjectProvenance, WorkspaceObject
from fangorn.roots.core.storage.paths import (
    format_workspace_data_prefix,
    is_under_prefix,
)

if TYPE_CHECKING:
    from mcp.types import TextContent

    from fangorn.heartwood.models import Dimensions


def _extension_for_mime(mime_type: str) -> str:
    ext = mimetypes.guess_extension(mime_type)
    # mimetypes returns .ksh for text/plain on some platforms
    if mime_type == "text/plain":
        return ".txt"
    return ext or ".bin"


class DocumentStorage:
    """Handles reading and writing document artifacts to S3.

    Unlike DatasetStorage which writes parquet, this service writes raw
    UTF-8 text content and returns WorkspaceObject with type=DOCUMENT.
    """

    def __init__(
        self,
        bucket: str,
        prefix: str = "xylem",
        source_name: str = "roots-platform-artifacts",
    ):
        self.bucket = bucket
        self.prefix = prefix.rstrip("/")
        self.source_name = source_name

    def get_output_location(
        self, workspace_id: str, artifact_id: str, mime_type: str
    ) -> str:
        """Generate S3 URI for an artifact.

        Key structure matches Xylem's S3ObjectHandler convention:
        {prefix}/{workspace_id}/{source_name}/{artifact_id}{ext}
        """
        ext = _extension_for_mime(mime_type)
        key = f"{self.prefix}/{workspace_id}/{self.source_name}/{artifact_id}{ext}"
        return f"s3://{self.bucket}/{key}"

    def workspace_prefix(self, workspace_id: str) -> str | None:
        """Return the S3 prefix this storage owns for one workspace.

        Every location ``get_output_location`` generates for ``workspace_id``
        sits under it: ``s3://{bucket}/{prefix}/{workspace_id}/{source_name}/``.
        ``None`` when no bucket is configured or the bucket or workspace id is
        malformed, so there is no boundary.
        """
        data_prefix = format_workspace_data_prefix(
            self.bucket, self.prefix, workspace_id
        )
        if data_prefix is None:
            return None
        return f"{data_prefix}/{self.source_name}/"

    def is_workspace_location(self, location: str, workspace_id: str) -> bool:
        """Whether ``location`` is an object under the workspace's own prefix.

        Catalogue records carry caller-influenced locations; this keeps the
        pod's S3 credentials from acting on another workspace's (or another
        server's) bytes.
        """
        if not workspace_id or "/" in workspace_id:
            return False
        prefix = self.workspace_prefix(workspace_id)
        return prefix is not None and is_under_prefix(location, prefix)

    def _require_workspace_location(self, location: str, workspace_id: str) -> None:
        if not self.is_workspace_location(location, workspace_id):
            raise ValueError(
                f"Location {location} is outside workspace {workspace_id}'s "
                f"{self.source_name} prefix"
            )

    def _parse_s3_uri(self, uri: str) -> tuple[str, str]:
        """Parse S3 URI into bucket and key."""
        if not uri.startswith("s3://"):
            raise ValueError(f"Invalid S3 URI: {uri}")
        path = uri[5:]
        parts = path.split("/", 1)
        if len(parts) != 2:
            raise ValueError(f"Invalid S3 URI: {uri}")
        return parts[0], parts[1]

    async def write_content(
        self, content: str, location: str, mime_type: str, workspace_id: str
    ) -> int:
        """Write UTF-8 content to S3.

        Args:
            content: Text to write.
            location: Target S3 URI; must sit under ``workspace_prefix``.
            mime_type: Content type stored on the object.
            workspace_id: Workspace the write is made on behalf of.

        Returns:
            Size in bytes of the written content.

        Raises:
            ValueError: If ``location`` is outside the workspace's prefix.
        """
        self._require_workspace_location(location, workspace_id)
        bucket, key = self._parse_s3_uri(location)
        content_bytes = content.encode("utf-8")
        logger.debug(f"Writing {len(content_bytes)} bytes to s3://{bucket}/{key}")

        async with aws_client("s3") as s3:
            await s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=content_bytes,
                ContentType=mime_type,
            )

        return len(content_bytes)

    async def read_content(self, location: str, workspace_id: str) -> str:
        """Read UTF-8 content from S3 with the workspace's read credentials.

        Raises:
            ValueError: If ``location`` is outside the workspace's prefix.
            ScopedStorageUnavailableError: If scoped credentials are on and
                cannot be issued for ``workspace_id``.
        """
        self._require_workspace_location(location, workspace_id)
        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Reading from s3://{bucket}/{key}")

        async with workspace_s3_client(workspace_id) as s3:
            response = await s3.get_object(Bucket=bucket, Key=key)
            body = await response["Body"].read()

        return body.decode("utf-8")

    async def delete_content(self, location: str, workspace_id: str) -> None:
        """Delete content from S3.

        Raises:
            ValueError: If ``location`` is outside the workspace's prefix.
        """
        self._require_workspace_location(location, workspace_id)
        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Deleting s3://{bucket}/{key}")

        async with aws_client("s3") as s3:
            await s3.delete_object(Bucket=bucket, Key=key)

    async def persist_and_respond(
        self,
        workspace_id: str,
        artifact_id: str,
        title: str,
        content: str,
        description: str,
        summary: str,
        mime_type: str,
        language: str | None = None,
        parent_ids: list[str] | None = None,
        dimensions: Dimensions | None = None,
    ) -> list[TextContent]:
        """Write content to S3 and return a standard MCP response.

        The response includes a WorkspaceObject with label="dataset" so the
        Xylem gateway registers it as a DOCUMENT workspace object.

        Args:
            dimensions: Optional dimensional axes for the document. A rendered
                map carries ``spatial`` (CRS + extent) so its geographic
                coverage is queryable like any other spatial object; a text
                report carries none.
        """
        location = self.get_output_location(workspace_id, artifact_id, mime_type)
        size = await self.write_content(content, location, mime_type, workspace_id)

        output = WorkspaceObject(
            id=artifact_id,
            workspace_id=workspace_id,
            structure=DataStructure.UNSTRUCTURED,
            location=location,
            title=title,
            description=description,
            mime_type=mime_type,
            language=language,
            size=size,
            dimensions=dimensions,
            status=DatasetStatus.COMPLETE,
            provenance=ObjectProvenance(
                source=self.source_name,
                query_timestamp=datetime.now(UTC).isoformat(),
                parent_ids=parent_ids or [],
            ),
        )
        return output.to_mcp_response(summary)

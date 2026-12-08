"""Module for a data store client intended to be used outside of the agent context.

Provides write access to the object store without integrating directly with sessions.
Workers use this client to upload datasets and update status via Xylem REST API.
"""

from typing import Any

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import XylemConfig
from fangorn.xylem.domain.interfaces import ObjectHandler
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.objects import DatasetObjectFactory
from fangorn.xylem.infrastructure.persistence import S3ObjectHandler


class DatastoreClient:
    """Client for uploading datasets to the datastore from MCP servers.

    This client provides a simplified interface for MCP servers to upload
    datasets without needing to manage sessions or complex context.
    """

    def __init__(self, object_handler: ObjectHandler):
        self.object_handler = object_handler

    async def upload(
        self,
        workspace_id: str,
        dataset_id: str,
        source: str,
        structure: DataStructure = DataStructure.STRUCTURED,
        data: Any = None,
        title: str | None = None,
        description: str | None = None,
        metadata: dict | None = None,
        tool_call: dict | None = None,
        **kwargs,
    ) -> WorkspaceObjectMeta | None:
        """Upload a dataset to the datastore.

        Args:
            workspace_id: The workspace identifier where the dataset belongs
            dataset_id: Unique identifier for this dataset
            source: Source of the data (e.g., tool name, service name)
            structure: Data structure (STRUCTURED, UNSTRUCTURED, BLOB)
            data: The actual data to store
            title: Human-readable title for the dataset
            description: Description of the dataset
            metadata: Additional metadata dictionary
            tool_call: Optional tool call information for tracking
            **kwargs: Additional keyword arguments for WorkspaceObjectMeta

        Returns:
            WorkspaceObjectMeta if successful, None if dataset is empty
        """
        metadata = metadata or {}

        meta = WorkspaceObjectMeta(
            id=dataset_id,
            workspace_id=workspace_id,
            structure=structure,
            tool_call=tool_call or {},
            source=source,
            title=title or f"{source}_{dataset_id[:8]}",
            description=description,
            metadata=metadata,
            **kwargs,
        )
        obj = DatasetObjectFactory.create(data, meta)
        logger.trace(f"Created object: {obj}")

        if obj.meta.size == 0:
            logger.warning(f"Object {obj.meta.id} has size 0. Skipping upload.")
            return None
        else:
            await self.object_handler.put(obj)
            return obj.meta


def setup_datastore_client(
    config: XylemConfig | None = None,
) -> tuple[bool, DatastoreClient | None]:
    """Checks if the Xylem Datastore should be used and returns a client.

    Args:
        config: Xylem configuration. If None, loads from environment variables.

    Returns:
        tuple[bool, DatastoreClient | None]: boolean for if the datastore should be used
        and if so, the client. Returns (False, None) if no S3 bucket configured.
    """
    if config is None:
        config = XylemConfig()

    if config.s3_bucket:
        logger.trace(f"Using datastore with bucket: {config.s3_bucket}")
        datastore_client = DatastoreClient(
            S3ObjectHandler(
                bucket=config.s3_bucket,
                prefix=config.s3_prefix,
                meta_prefix=config.s3_meta_prefix,
            )
        )
        return True, datastore_client
    else:
        logger.trace("Not using datastore - no S3 bucket configured")
        return False, None

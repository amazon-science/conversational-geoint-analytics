"""Object handler protocol for dataset storage."""

from typing import Protocol

from fangorn.xylem.domain.models import ALLOWED_OBJECT_TYPES, WorkspaceObjectMeta


class ObjectHandler(Protocol):
    """Protocol for dataset object storage backends."""

    bucket: str
    """Name of the bucket the handler writes to and reads from."""

    prefix: str
    """Key prefix workspace datasets are written under (``XYLEM_S3_PREFIX``)."""

    async def get(self, dataset: WorkspaceObjectMeta) -> ALLOWED_OBJECT_TYPES:
        """Retrieve a dataset object from storage.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            The dataset object (FeatureCollection or GeoDataFrame)
        """
        ...

    async def get_raw(self, dataset: WorkspaceObjectMeta) -> bytes | None:
        """Retrieve raw bytes from storage without deserialization.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            Raw bytes or None if not found
        """
        ...

    async def put(self, obj: "DatasetObject") -> None:  # noqa: F821
        """Store a dataset object.

        Args:
            obj: The dataset object to store
        """
        ...

    async def exists(self, dataset: WorkspaceObjectMeta) -> bool:
        """Check if a dataset exists in storage.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            True if the dataset exists
        """
        ...

    async def delete(self, dataset: WorkspaceObjectMeta) -> bool:
        """Delete a dataset from storage.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            True if deleted, False if not found
        """
        ...

    async def content_length(self, dataset: WorkspaceObjectMeta) -> int | None:
        """Byte size of the stored object, or None if it is not in storage.

        One HEAD answers both "did it arrive" and "how big is it", so a caller
        that needs the size never has to trust a client's claim about it.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            Size in bytes, or None if the object does not exist
        """
        ...

    async def generate_presigned_put_url(
        self,
        dataset: WorkspaceObjectMeta,
        content_type: str = "application/octet-stream",
        expires_in: int = 3600,
    ) -> tuple[str, str]:
        """Mint a presigned PUT URL for direct client upload.

        Signs the stored ``location`` when one is set, so a caller that records
        the location first signs exactly the key it recorded. Without one the
        key is reconstructed, and the returned key is then the only reliable
        record of where the bytes will land.

        Args:
            dataset: Dataset metadata identifying the object
            content_type: MIME type the client must send, bound into the
                signature
            expires_in: URL lifetime in seconds

        Returns:
            Tuple of (presigned_url, storage_key)
        """
        ...

    async def generate_presigned_get_url(
        self,
        dataset: WorkspaceObjectMeta,
        *,
        filename: str | None = None,
        expires_in: int = 900,
    ) -> tuple[str, str]:
        """Mint a presigned GET URL for direct client download.

        Args:
            dataset: Dataset metadata identifying the object
            filename: Name to suggest to the browser. Defaults to the key's
                basename. Sanitized by the implementation regardless of origin.
            expires_in: URL lifetime in seconds

        Returns:
            Tuple of (presigned_url, filename_offered_to_the_browser)
        """
        ...

    def get_location(self, dataset: WorkspaceObjectMeta, *args, **kwargs) -> str:
        """Get the storage location for a dataset.

        Args:
            dataset: Dataset metadata identifying the object

        Returns:
            Storage location string (e.g., S3 URI)
        """
        ...

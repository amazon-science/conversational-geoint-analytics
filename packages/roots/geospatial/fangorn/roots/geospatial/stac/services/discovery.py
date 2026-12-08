"""STAC catalog discovery service.

Fetches collections from a STAC catalog at startup and returns
structured metadata used for dynamic tool generation.
"""

from __future__ import annotations

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.stac.clients.stac import StacClient
from fangorn.roots.geospatial.stac.models.stac import StacCollectionMetadata


class StacCatalogDiscovery:
    """Discovers collections from a STAC catalog and returns structured metadata.

    Used during server startup to enumerate all available collections and
    extract the metadata needed to generate per-collection query tools.
    """

    def __init__(self, stac_client: StacClient) -> None:
        self._client = stac_client

    async def discover_collections(
        self,
        *,
        max_collections: int = 200,
    ) -> list[StacCollectionMetadata]:
        """Fetch all collections from the catalog and parse into metadata.

        Args:
            max_collections: Maximum number of collections to discover.

        Returns:
            List of StacCollectionMetadata for each discovered collection.
        """
        logger.info("Starting STAC catalog discovery...")

        try:
            catalog = await self._client.get_catalog()
            catalog_id = catalog.get("id", "unknown")
            catalog_title = catalog.get("title", catalog_id)
            logger.info(f"Connected to catalog: {catalog_title} ({catalog_id})")
        except Exception as e:
            logger.error(f"Failed to connect to STAC catalog: {e}")
            raise

        raw_collections = await self._client.list_collections(limit=max_collections)
        logger.info(f"Discovered {len(raw_collections)} collections")

        metadata_list: list[StacCollectionMetadata] = []
        for raw in raw_collections:
            try:
                metadata = StacCollectionMetadata.from_stac(raw)
                metadata_list.append(metadata)
                logger.debug(
                    f"  Collection: {metadata.id} ({metadata.title or 'no title'})"
                )
            except Exception as e:
                coll_id = raw.get("id", "unknown")
                logger.warning(f"Failed to parse collection '{coll_id}': {e}")
                continue

        logger.info(
            f"Successfully parsed {len(metadata_list)} collection metadata entries"
        )
        return metadata_list

"""STAC tool registration manager.

Generates tool metadata (name, description, parameters) from discovered
collection metadata, following the ESRI dynamic tool pattern.
"""

from __future__ import annotations

import re

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.stac.models.stac import StacCollectionMetadata


class StacToolRegistrationManager:
    """Manages dynamic tool registration from discovered STAC collections.

    Creates tool metadata with rich descriptions derived from collection
    metadata (extent, assets, platforms, instruments) and maintains a
    mapping of tool_name -> collection_id for runtime lookup.
    """

    def __init__(self) -> None:
        self._tool_to_collection: dict[str, str] = {}
        self._collection_metadata: dict[str, StacCollectionMetadata] = {}

    def generate_tool_name(self, collection_id: str) -> str:
        """Generate a valid MCP tool name from a collection ID.

        Tool names must be alphanumeric only (A-Za-z0-9). Hyphens and
        underscores in collection IDs are removed and the following
        character is capitalized to produce PascalCase.

        Examples:
            "sentinel-2-l2a" -> "Sentinel2L2a"
            "landsat-c2-l2" -> "LandsatC2L2"
            "cop-dem-glo-30" -> "CopDemGlo30"
        """
        parts = re.split(r"[^a-zA-Z0-9]+", collection_id)
        name = "".join(part.capitalize() for part in parts if part)

        if name and not name[0].isalpha():
            name = f"Stac{name}"

        if not name:
            name = "StacCollection"

        return name

    def generate_tool_metadata(
        self,
        collection: StacCollectionMetadata,
    ) -> dict:
        """Generate MCP tool metadata from a collection's metadata.

        Returns a dict with keys: name, description, collection_id.
        The description is built entirely from catalog metadata.
        """
        tool_name = self.generate_tool_name(collection.id)
        description = self._build_description(collection)

        return {
            "name": tool_name,
            "description": description,
            "collection_id": collection.id,
        }

    def create_tool_registration_list(
        self,
        collections: list[StacCollectionMetadata],
    ) -> list[dict]:
        """Generate tool metadata for all discovered collections.

        Also stores the collection_id mapping for runtime lookup.

        Returns:
            List of tool metadata dicts ready for registration.
        """
        registrations: list[dict] = []
        seen_names: set[str] = set()

        for collection in collections:
            metadata = self.generate_tool_metadata(collection)
            tool_name = metadata["name"]

            # Handle name collisions by appending a numeric suffix
            base_name = tool_name
            counter = 2
            while tool_name in seen_names:
                tool_name = f"{base_name}{counter}"
                counter += 1
            metadata["name"] = tool_name

            seen_names.add(tool_name)
            self._tool_to_collection[tool_name] = collection.id
            self._collection_metadata[collection.id] = collection
            registrations.append(metadata)

        logger.info(f"Generated {len(registrations)} tool registrations")
        return registrations

    def get_collection_id(self, tool_name: str) -> str | None:
        """Look up the collection_id for a registered tool name."""
        return self._tool_to_collection.get(tool_name)

    def get_collection_metadata(
        self, collection_id: str
    ) -> StacCollectionMetadata | None:
        """Get the full metadata for a collection by ID."""
        return self._collection_metadata.get(collection_id)

    def get_registration_summary(self) -> dict:
        """Return a summary of all registered tools."""
        return {
            "total_tools": len(self._tool_to_collection),
            "collections": [
                {
                    "tool_name": name,
                    "collection_id": coll_id,
                    "title": (
                        self._collection_metadata[coll_id].title
                        if coll_id in self._collection_metadata
                        else None
                    ),
                }
                for name, coll_id in sorted(self._tool_to_collection.items())
            ],
        }

    def _build_description(self, collection: StacCollectionMetadata) -> str:
        """Build a rich tool description from collection metadata."""
        parts: list[str] = []

        title = collection.title or collection.id
        parts.append(f"Query items from the {title} collection.")

        if collection.description:
            desc = collection.description
            if len(desc) > 300:
                desc = desc[:297] + "..."
            parts.append(f"\n{desc}")

        if collection.extent and collection.extent.spatial_bbox:
            bbox = collection.extent.spatial_bbox[0]
            if len(bbox) >= 4:
                parts.append(
                    f"\nSpatial coverage: "
                    f"[{bbox[0]:.2f}, {bbox[1]:.2f}, {bbox[2]:.2f}, {bbox[3]:.2f}]"
                )

        if collection.extent and collection.extent.temporal_interval:
            interval = collection.extent.temporal_interval[0]
            start = interval[0] or "open"
            end = interval[1] or "ongoing"
            parts.append(f"Temporal coverage: {start} to {end}")

        platforms = collection.summaries.get("platform")
        if isinstance(platforms, list) and platforms:
            parts.append(f"Platforms: {', '.join(str(p) for p in platforms[:5])}")

        instruments = collection.summaries.get("instruments")
        if isinstance(instruments, list) and instruments:
            parts.append(f"Instruments: {', '.join(str(i) for i in instruments[:5])}")

        if collection.item_assets:
            asset_keys = sorted(collection.item_assets.keys())[:10]
            parts.append(f"Available assets: {', '.join(asset_keys)}")

        if collection.keywords:
            parts.append(f"Keywords: {', '.join(collection.keywords[:8])}")

        return "\n".join(parts)

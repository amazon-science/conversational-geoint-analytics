"""Pydantic models for STAC API responses."""

from __future__ import annotations

from pydantic import BaseModel, Field


class StacExtent(BaseModel):
    """Spatial and temporal extent of a collection."""

    spatial_bbox: list[list[float]] | None = Field(default=None)
    temporal_interval: list[list[str | None]] | None = Field(default=None)

    @classmethod
    def from_stac(cls, extent: dict) -> StacExtent:
        spatial = extent.get("spatial", {})
        temporal = extent.get("temporal", {})
        return cls(
            spatial_bbox=spatial.get("bbox"),
            temporal_interval=temporal.get("interval"),
        )


class StacAssetSummary(BaseModel):
    """Summary of a STAC asset."""

    key: str
    title: str | None = None
    media_type: str | None = Field(default=None)
    roles: list[str] = Field(default_factory=list)
    href: str


class StacItemSummary(BaseModel):
    """Summary of a STAC item for display."""

    id: str
    collection: str | None = None
    datetime: str | None = None
    bbox: list[float] | None = None
    cloud_cover: float | None = None
    asset_count: int = 0
    properties_keys: list[str] = Field(default_factory=list)
    assets: dict[str, StacAssetSummary] = Field(default_factory=dict)

    @classmethod
    def from_feature(cls, feature: dict) -> StacItemSummary:
        props = feature.get("properties", {})
        raw_assets = feature.get("assets", {})
        asset_summaries = {
            key: StacAssetSummary(
                key=key,
                title=asset.get("title"),
                media_type=asset.get("type"),
                roles=asset.get("roles", []),
                href=asset.get("href", ""),
            )
            for key, asset in raw_assets.items()
        }
        return cls(
            id=feature.get("id", ""),
            collection=feature.get("collection") or props.get("collection"),
            datetime=props.get("datetime"),
            bbox=feature.get("bbox"),
            cloud_cover=props.get("eo:cloud_cover"),
            asset_count=len(raw_assets),
            properties_keys=sorted(props.keys()),
            assets=asset_summaries,
        )


class StacCollectionSummary(BaseModel):
    """Summary of a STAC collection for display."""

    id: str
    title: str | None = None
    description: str | None = None
    extent: StacExtent | None = None
    item_type: str | None = None
    license: str | None = None
    keywords: list[str] = Field(default_factory=list)

    @classmethod
    def from_stac(cls, collection: dict) -> StacCollectionSummary:
        extent = None
        if "extent" in collection:
            extent = StacExtent.from_stac(collection["extent"])
        return cls(
            id=collection.get("id", ""),
            title=collection.get("title"),
            description=collection.get("description"),
            extent=extent,
            item_type=collection.get("itemType"),
            license=collection.get("license"),
            keywords=collection.get("keywords", []),
        )


class StacCollectionMetadata(BaseModel):
    """Rich metadata for a discovered STAC collection, used for dynamic tool generation.

    Contains all information needed to generate a per-collection query tool
    with a meaningful description derived from catalog metadata.
    """

    id: str = Field(description="Collection identifier")
    title: str | None = Field(default=None, description="Human-readable title")
    description: str | None = Field(default=None, description="Collection description")
    extent: StacExtent | None = Field(
        default=None, description="Spatial/temporal extent"
    )
    item_assets: dict[str, dict] = Field(
        default_factory=dict,
        description="Asset types available on items in this collection",
    )
    summaries: dict[str, list | dict] = Field(
        default_factory=dict,
        description="Property summaries (platforms, instruments, bands, etc.)",
    )
    keywords: list[str] = Field(default_factory=list, description="Collection keywords")
    license: str | None = Field(default=None, description="License identifier")
    queryable_properties: list[str] = Field(
        default_factory=list,
        description="Properties available for filtering/querying",
    )

    @classmethod
    def from_stac(cls, collection: dict) -> StacCollectionMetadata:
        """Parse a raw STAC collection JSON into structured metadata."""
        extent = None
        if "extent" in collection:
            extent = StacExtent.from_stac(collection["extent"])

        # Extract queryable properties from summaries keys
        summaries = collection.get("summaries", {})
        queryable = sorted(summaries.keys()) if summaries else []

        return cls(
            id=collection.get("id", ""),
            title=collection.get("title"),
            description=collection.get("description"),
            extent=extent,
            item_assets=collection.get("item_assets", {}),
            summaries=summaries,
            keywords=collection.get("keywords", []),
            license=collection.get("license"),
            queryable_properties=queryable,
        )

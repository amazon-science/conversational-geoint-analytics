"""Formatting helpers for STAC responses."""

from __future__ import annotations

from fangorn.roots.geospatial.stac.models.stac import (
    StacAssetSummary,
    StacCollectionSummary,
    StacItemSummary,
)


def format_collections(collections: list[StacCollectionSummary]) -> str:
    """Format a list of collections for display."""
    if not collections:
        return "No collections found in this catalog."

    lines = [f"# STAC Collections ({len(collections)})\n"]
    for c in collections:
        title = c.title or c.id
        lines.append(f"## {title}")
        lines.append(f"- **ID**: `{c.id}`")
        if c.description:
            desc = c.description[:200]
            if len(c.description) > 200:
                desc += "..."
            lines.append(f"- **Description**: {desc}")
        if c.license:
            lines.append(f"- **License**: {c.license}")
        if c.keywords:
            lines.append(f"- **Keywords**: {', '.join(c.keywords[:10])}")
        if c.extent and c.extent.spatial_bbox:
            bbox = c.extent.spatial_bbox[0]
            lines.append(
                f"- **Bbox**: [{bbox[0]:.2f}, {bbox[1]:.2f}, {bbox[2]:.2f}, {bbox[3]:.2f}]"
            )
        if c.extent and c.extent.temporal_interval:
            interval = c.extent.temporal_interval[0]
            start = interval[0] or "open"
            end = interval[1] or "ongoing"
            lines.append(f"- **Temporal**: {start} to {end}")
        lines.append("")

    return "\n".join(lines)


def format_collection_detail(collection: StacCollectionSummary, raw: dict) -> str:
    """Format detailed collection metadata."""
    lines = [f"# Collection: {collection.title or collection.id}\n"]
    lines.append(f"**ID**: `{collection.id}`")
    if collection.description:
        lines.append(f"\n{collection.description}\n")
    if collection.license:
        lines.append(f"**License**: {collection.license}")
    if collection.keywords:
        lines.append(f"**Keywords**: {', '.join(collection.keywords)}")

    if collection.extent:
        lines.append("\n## Extent")
        if collection.extent.spatial_bbox:
            bbox = collection.extent.spatial_bbox[0]
            lines.append(
                f"- Spatial: [{bbox[0]:.4f}, {bbox[1]:.4f}, {bbox[2]:.4f}, {bbox[3]:.4f}]"
            )
        if collection.extent.temporal_interval:
            interval = collection.extent.temporal_interval[0]
            lines.append(
                f"- Temporal: {interval[0] or 'open'} to {interval[1] or 'ongoing'}"
            )

    summaries = raw.get("summaries", {})
    if summaries:
        lines.append("\n## Summaries")
        for key, value in sorted(summaries.items()):
            if isinstance(value, list) and len(value) <= 10:
                lines.append(f"- **{key}**: {value}")
            elif isinstance(value, dict):
                lines.append(f"- **{key}**: {value}")
            else:
                lines.append(f"- **{key}**: ({type(value).__name__})")

    item_assets = raw.get("item_assets", {})
    if item_assets:
        lines.append("\n## Available Asset Types")
        for key, asset in sorted(item_assets.items()):
            title = asset.get("title", key)
            media = asset.get("type", "unknown")
            roles = asset.get("roles", [])
            lines.append(f"- **{key}**: {title} ({media}) [{', '.join(roles)}]")

    return "\n".join(lines)


def format_items(items: list[StacItemSummary], collection_id: str) -> str:
    """Format a list of items for display."""
    if not items:
        return f"No items found in collection `{collection_id}`."

    lines = [f"# Items in `{collection_id}` ({len(items)})\n"]
    for item in items:
        lines.append(f"## {item.id}")
        if item.datetime:
            lines.append(f"- **Datetime**: {item.datetime}")
        if item.bbox:
            lines.append(
                f"- **Bbox**: [{item.bbox[0]:.4f}, {item.bbox[1]:.4f}, "
                f"{item.bbox[2]:.4f}, {item.bbox[3]:.4f}]"
            )
        if item.cloud_cover is not None:
            lines.append(f"- **Cloud cover**: {item.cloud_cover:.1f}%")
        lines.append(f"- **Assets**: {item.asset_count}")
        lines.append("")

    return "\n".join(lines)


def format_item_detail(feature: dict) -> str:
    """Format a single item with full detail."""
    props = feature.get("properties", {})
    assets = feature.get("assets", {})
    item_id = feature.get("id", "unknown")
    collection = feature.get("collection") or props.get("collection", "unknown")

    lines = [f"# Item: {item_id}\n"]
    lines.append(f"**Collection**: `{collection}`")

    if props.get("datetime"):
        lines.append(f"**Datetime**: {props['datetime']}")
    if feature.get("bbox"):
        bbox = feature["bbox"]
        lines.append(
            f"**Bbox**: [{bbox[0]:.4f}, {bbox[1]:.4f}, {bbox[2]:.4f}, {bbox[3]:.4f}]"
        )

    lines.append("\n## Properties")
    skip_keys = {"datetime", "created", "updated"}
    for key in sorted(props.keys()):
        if key in skip_keys:
            continue
        val = props[key]
        if val is not None:
            lines.append(f"- **{key}**: {val}")

    if assets:
        lines.append(f"\n## Assets ({len(assets)})")
        for key, asset in sorted(assets.items()):
            asset_summary = StacAssetSummary(
                key=key,
                title=asset.get("title"),
                media_type=asset.get("type"),
                roles=asset.get("roles", []),
                href=asset.get("href", ""),
            )
            title = asset_summary.title or key
            media = asset_summary.media_type or "unknown"
            roles = (
                f" [{', '.join(asset_summary.roles)}]" if asset_summary.roles else ""
            )
            lines.append(f"- **{key}**: {title} ({media}){roles}")

    return "\n".join(lines)

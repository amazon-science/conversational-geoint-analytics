"""OGC query result models.

This module provides models for WFS query results, extending
geojson-pydantic's FeatureCollection with WFS-specific metadata.
"""

from geojson_pydantic import FeatureCollection
from pydantic import BaseModel, Field, computed_field

from fangorn.roots.geospatial.ogc.models.types import WFSCRS, RequestMethod, WFSLink


class WFSFeatureCollection(FeatureCollection):
    """Extended FeatureCollection with WFS metadata.

    Extends geojson-pydantic's FeatureCollection to include
    WFS-specific fields like pagination info and CRS.
    """

    total_features: int | None = Field(
        default=None,
        alias="totalFeatures",
        description="Total number of features matching the query.",
    )
    number_matched: int | None = Field(
        default=None,
        alias="numberMatched",
        description="Number of features matched (WFS 2.0).",
    )
    number_returned: int | None = Field(
        default=None,
        alias="numberReturned",
        description="Number of features returned in this response.",
    )
    timestamp: str | None = Field(
        default=None,
        alias="timeStamp",
        description="Timestamp of the response.",
    )
    links: list[WFSLink] = Field(
        default_factory=list,
        description="Pagination and related links.",
    )
    crs: WFSCRS | None = Field(
        default=None,
        description="Coordinate reference system of the features.",
    )

    model_config = {
        "populate_by_name": True,
    }

    @computed_field
    def has_next(self) -> bool:
        """Check if there is a next page of results."""
        if self.links:
            next_pages = [link for link in self.links if link.rel == "next"]
            return len(next_pages) > 0
        return False

    @computed_field
    def next_page_url(self) -> str | None:
        """Get the URL for the next page of results."""
        if self.links:
            next_pages = [link for link in self.links if link.rel == "next"]
            if next_pages:
                return next_pages[0].href
        return None


class QueryResult(BaseModel):
    """Result of a WFS query operation.

    Contains the feature collection along with request metadata
    for debugging and logging purposes.
    """

    features: WFSFeatureCollection = Field(
        description="The returned feature collection.",
    )
    request_url: str = Field(
        description="URL used for the WFS request.",
    )
    method: RequestMethod = Field(
        description="HTTP method used for the request.",
    )
    typename: str = Field(
        description="Layer typename that was queried.",
    )
    post_body: dict | str | None = Field(
        default=None,
        description="POST body if POST method was used.",
    )

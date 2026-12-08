from geojson_pydantic import Feature, FeatureCollection
from pydantic import BaseModel, Field


class EsriQueryResponse(BaseModel):
    """Raw response from ESRI query endpoint with pagination metadata."""

    features: list[dict] = Field(default_factory=list)
    exceeded_transfer_limit: bool = Field(
        default=False,
        description="True if more results are available beyond this page",
    )


class EsriFeatureQueryOutput(FeatureCollection):
    """GeoJSON FeatureCollection output from ESRI queries."""

    features: list[Feature]
    exceeded_transfer_limit: bool = Field(
        default=False,
        description="True if more results are available beyond this page",
    )

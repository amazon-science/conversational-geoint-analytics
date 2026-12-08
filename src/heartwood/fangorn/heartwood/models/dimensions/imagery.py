"""Imagery dimensional capability."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import field_validator, model_validator

from fangorn.heartwood.models.dimensions.base import DimensionInfo, Hint


class ImageryRepresentation(StrEnum):
    """How the pixels (or the absence of them) are described.

    ``VECTOR`` geometry scales without resampling and has no bands; ``RASTER``
    is a pixel grid that does. The distinction decides whether resampling,
    band selection and resolution are meaningful operations on the object.
    """

    VECTOR = "vector"
    RASTER = "raster"


class ImageryInfo(DimensionInfo):
    """Imagery dimensional capability — an object whose payload is a picture.

    Deliberately encoding-agnostic so one axis describes a rendered SVG map, a
    PNG/JPEG export, a GeoTIFF scene and a map tile:

    - ``mime_type`` on the WorkspaceObject owns the **encoding**; this axis
      never repeats it.
    - :class:`~fangorn.heartwood.models.dimensions.spatial.SpatialInfo` owns the
      **CRS and geographic coverage**; this axis owns only the *image* frame
      (pixels and the view box), plus the transform that ties the two
      together.
    - :class:`~fangorn.heartwood.models.dimensions.temporal.TemporalInfo` composes
      alongside for collected imagery (acquisition time).

    Everything is optional so a producer declares what it actually knows: the
    boundary renderer knows its pixel frame exactly, a tile source may know
    only its representation.

    All fields are ``Hint``-annotated: unlike tabular statistics or a spatial
    extent, image geometry is not derivable from the stored bytes by the
    catalogue, so it has to survive ``to_hint()`` into Xylem's JSONB or it is
    lost.
    """

    representation: Annotated[ImageryRepresentation | None, Hint] = None
    """Vector geometry or a raster pixel grid."""

    width_px: Annotated[int | None, Hint] = None
    height_px: Annotated[int | None, Hint] = None
    """Intrinsic pixel dimensions of the image frame."""

    view_box: Annotated[list[float] | None, Hint] = None
    """SVG-style user-space box as [min_x, min_y, width, height].

    Vector imagery has a user-space coordinate system that need not match its
    pixel dimensions, so an overlay author needs this to place geometry.
    """

    color_space: Annotated[str | None, Hint] = None
    """Colour interpretation of the samples, e.g. "sRGB", "gray".

    Free-form: the useful set is open-ended (sRGB, gray, CMYK, multispectral
    band designations) and an enum here would reject valid future values.
    """

    band_count: Annotated[int | None, Hint] = None
    """Number of raster bands (1 for panchromatic, 3 for RGB, N for
    multispectral). Meaningless for vector imagery and rejected there."""

    resolution_m: Annotated[float | None, Hint] = None
    """Ground sample distance in metres per pixel, when known.

    Named in metres rather than reusing SpatialInfo's free-text ``resolution``
    because a numeric GSD is what makes two rasters comparable.
    """

    image_to_spatial: Annotated[list[float] | None, Hint] = None
    """Affine transform mapping pixel (col, row) to CRS (x, y).

    Six coefficients in GDAL geotransform order:
    ``[x_origin, x_pixel_size, x_rotation, y_origin, y_rotation, y_pixel_size]``
    so ``x = c[0] + col*c[1] + row*c[2]`` and
    ``y = c[3] + col*c[4] + row*c[5]``. This is what makes a raster
    georeferenced rather than merely tagged with an extent; a renderer that
    fits an image to a bbox does not need it.
    """

    @field_validator("width_px", "height_px", "band_count")
    @classmethod
    def validate_positive(cls, v: int | None) -> int | None:
        if v is not None and v <= 0:
            raise ValueError(f"Pixel dimensions and band count must be > 0, got {v}")
        return v

    @field_validator("resolution_m")
    @classmethod
    def validate_resolution(cls, v: float | None) -> float | None:
        if v is not None and v <= 0:
            raise ValueError(f"resolution_m must be > 0, got {v}")
        return v

    @field_validator("view_box")
    @classmethod
    def validate_view_box(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return v
        if len(v) != 4:
            raise ValueError(
                f"view_box must be [min_x, min_y, width, height] (4 values), "
                f"got {len(v)}"
            )
        if v[2] <= 0 or v[3] <= 0:
            raise ValueError(f"view_box width and height must be > 0, got {v}")
        return v

    @field_validator("image_to_spatial")
    @classmethod
    def validate_transform(cls, v: list[float] | None) -> list[float] | None:
        if v is not None and len(v) != 6:
            raise ValueError(
                f"image_to_spatial must be a 6-coefficient affine transform, "
                f"got {len(v)}"
            )
        return v

    @model_validator(mode="after")
    def validate_representation_consistency(self) -> ImageryInfo:
        """Reject raster-only properties on vector imagery.

        Bands and a ground sample distance describe a pixel grid. Allowing
        them on vector geometry would let a consumer branch on a value that
        cannot mean anything.
        """
        if self.representation is not ImageryRepresentation.VECTOR:
            return self
        raster_only = [
            name
            for name in ("band_count", "resolution_m")
            if getattr(self, name) is not None
        ]
        if raster_only:
            raise ValueError(
                f"raster-only fields cannot be set on vector imagery: "
                f"{', '.join(raster_only)}"
            )
        return self

    def propagate(self, output_columns: set[str]) -> None:
        """Imagery never propagates through a tabular transform.

        The axis describes rendered bytes, not columns, so there is nothing
        for a column-based transform to preserve: any operation producing new
        imagery re-declares the axis for the image it actually produced.
        Returning None rather than inheriting the base ``ColumnBound`` scan is
        explicit, since this dimension has no column bindings at all.
        """
        return None

    def overlaps(self, other: DimensionInfo) -> bool:
        """Two images are correlatable when their representations agree.

        Imagery is not a correlation axis in the sense spatial and temporal
        are — geographic and time overlap live on those axes, and this one
        deliberately does not duplicate them. What it can answer is whether
        two objects are the same *kind* of picture, so a consumer does not try
        to resample vector geometry or diff an SVG against a GeoTIFF. An
        undeclared representation stays permissive, matching SpatialInfo's
        treatment of an unknown extent.
        """
        if not isinstance(other, ImageryInfo):
            return False
        if self.representation is None or other.representation is None:
            return True
        return self.representation == other.representation

    @property
    def summary(self) -> str:
        parts: list[str] = []
        if self.representation:
            parts.append(self.representation.value)
        if self.width_px and self.height_px:
            parts.append(f"{self.width_px}x{self.height_px}px")
        if self.band_count:
            parts.append(f"{self.band_count}band")
        if self.resolution_m:
            parts.append(f"{self.resolution_m}m/px")
        if self.image_to_spatial:
            parts.append("georeferenced")
        return f"imagery({', '.join(parts)})" if parts else "imagery()"

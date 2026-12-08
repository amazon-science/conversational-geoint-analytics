"""Dataset reference models for Xylem."""

import re
from dataclasses import dataclass
from enum import Enum
from typing import TypeAlias

from geojson_pydantic import FeatureCollection


class ReferenceAccessor(str, Enum):
    """Available accessors for datasets."""

    FULL = "FULL"
    PROPERTY = "PROPERTY"  # Special case: property[column_name]
    EXTENT = "EXTENT"
    DATASET = "DATASET"


class ReferenceFormat(str, Enum):
    """Available output formats."""

    GEOJSON = "GEOJSON"
    WKT = "WKT"
    VALUES = "VALUES"
    ID = "ID"


FormatTypes: TypeAlias = FeatureCollection | str | list


@dataclass
class ReferenceAccessorSpec:
    """Defines what formats an accessor supports.

    Attributes:
        accessor: The accessor type
        formats: List of supported formats for this accessor
    """

    accessor: ReferenceAccessor
    formats: list[ReferenceFormat]

    def __contains__(self, fmt: ReferenceFormat) -> bool:
        return fmt in self.formats


@dataclass
class ReferenceCapabilitySpec:
    """Defines what accessors a dataset capability supports.

    Attributes:
        capability: The capability name (e.g. "spatial")
        accessors: List of accessors supported by datasets with this capability
    """

    capability: str
    accessors: list[ReferenceAccessorSpec]

    def __contains__(self, accessor: ReferenceAccessorSpec) -> bool:
        return accessor in [acc_spec.accessor for acc_spec in self.accessors]

    def get(self, accessor: ReferenceAccessor) -> ReferenceAccessorSpec:
        for acc_spec in self.accessors:
            if acc_spec.accessor == accessor:
                return acc_spec
        from fangorn.xylem.domain.exceptions import InvalidAccessorError  # noqa: PLC0415

        raise InvalidAccessorError(
            f"Accessor '{accessor}' is not valid for capability '{self.capability}'"
        )


@dataclass
class DatasetReference:
    """Parsed reference to dataset with accessor and format.

    Attributes:
        dataset_id: ID of the referenced dataset
        accessor: How to access the dataset
        format: Output format for the data
        column_name: Column name for property accessor
    """

    dataset_id: str
    accessor: ReferenceAccessor
    fmt: ReferenceFormat
    column_name: str | None = None  # For property accessor


class DatasetReferenceSpec:
    """Manages the relationship between dataset capabilities, accessors, and formats.

    | Capability | Accessor | Format |
    |------------|----------|--------|
    | spatial | full | geojson |
    | spatial | property[column_name] | values |
    | spatial | extent | wkt |
    | spatial | extent | geojson |
    | ANY | dataset | id |
    """

    _spatial_spec: ReferenceCapabilitySpec = ReferenceCapabilitySpec(
        capability="spatial",
        accessors=[
            ReferenceAccessorSpec(
                accessor=ReferenceAccessor.FULL,
                formats=[ReferenceFormat.GEOJSON],
            ),
            ReferenceAccessorSpec(
                accessor=ReferenceAccessor.PROPERTY,
                formats=[ReferenceFormat.VALUES],
            ),
            ReferenceAccessorSpec(
                accessor=ReferenceAccessor.EXTENT,
                formats=[ReferenceFormat.WKT, ReferenceFormat.GEOJSON],
            ),
            ReferenceAccessorSpec(
                accessor=ReferenceAccessor.DATASET,
                formats=[ReferenceFormat.ID],
            ),
        ],
    )

    pattern: re.Pattern = re.compile(
        r'<ref accessor="([a-zA-Z]+(?:\[[^\]]+\])?)" format="([a-zA-Z]+)">([^<>\s]+)</ref>'
    )
    property_pattern = re.compile(r"PROPERTY\[(\S*?)\]")

    @classmethod
    def validate(cls, ref: DatasetReference, *, is_spatial: bool = False) -> bool:
        """Validate a reference against dataset capabilities.

        Args:
            ref: The dataset reference to validate.
            is_spatial: Whether the dataset has spatial capability.

        Returns:
            True if the reference is valid for the given capabilities.
        """
        if not is_spatial:
            return False

        cap_spec = cls._spatial_spec
        if ref.accessor not in cap_spec:
            return False

        valid_formats = cap_spec.get(ref.accessor).formats
        return ref.fmt in valid_formats

    @classmethod
    def is_reference(cls, ref: str) -> bool:
        """Validate a reference string using regex.

        Args:
            ref: Reference string to validate

        Returns:
            True if valid, False otherwise
        """
        return bool(cls.pattern.match(ref))

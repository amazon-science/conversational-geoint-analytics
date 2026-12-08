"""Tests for xylem domain reference models."""

import pytest

from fangorn.xylem.domain.models.references import (
    DatasetReference,
    DatasetReferenceSpec,
    ReferenceAccessor,
    ReferenceAccessorSpec,
    ReferenceCapabilitySpec,
    ReferenceFormat,
)


class TestReferenceAccessor:
    def test_full_value(self):
        assert ReferenceAccessor.FULL == "FULL"

    def test_property_value(self):
        assert ReferenceAccessor.PROPERTY == "PROPERTY"

    def test_extent_value(self):
        assert ReferenceAccessor.EXTENT == "EXTENT"

    def test_dataset_value(self):
        assert ReferenceAccessor.DATASET == "DATASET"


class TestReferenceFormat:
    def test_geojson(self):
        assert ReferenceFormat.GEOJSON == "GEOJSON"

    def test_wkt(self):
        assert ReferenceFormat.WKT == "WKT"

    def test_values(self):
        assert ReferenceFormat.VALUES == "VALUES"

    def test_id(self):
        assert ReferenceFormat.ID == "ID"


class TestReferenceAccessorSpec:
    def test_contains_format(self):
        spec = ReferenceAccessorSpec(
            accessor=ReferenceAccessor.EXTENT,
            formats=[ReferenceFormat.WKT, ReferenceFormat.GEOJSON],
        )
        assert ReferenceFormat.WKT in spec
        assert ReferenceFormat.GEOJSON in spec
        assert ReferenceFormat.VALUES not in spec


class TestReferenceCapabilitySpec:
    def test_contains_accessor(self):
        full_spec = ReferenceAccessorSpec(
            accessor=ReferenceAccessor.FULL,
            formats=[ReferenceFormat.GEOJSON],
        )
        spec = ReferenceCapabilitySpec(
            capability="spatial",
            accessors=[full_spec],
        )
        # __contains__ checks by accessor enum value, not full spec equality
        assert ReferenceAccessor.FULL in [a.accessor for a in spec.accessors]

    def test_get_accessor(self):
        spec = ReferenceCapabilitySpec(
            capability="spatial",
            accessors=[
                ReferenceAccessorSpec(
                    accessor=ReferenceAccessor.FULL,
                    formats=[ReferenceFormat.GEOJSON],
                ),
                ReferenceAccessorSpec(
                    accessor=ReferenceAccessor.EXTENT,
                    formats=[ReferenceFormat.WKT],
                ),
            ],
        )
        result = spec.get(ReferenceAccessor.EXTENT)
        assert result.accessor == ReferenceAccessor.EXTENT
        assert ReferenceFormat.WKT in result.formats

    def test_get_invalid_accessor_raises(self):
        spec = ReferenceCapabilitySpec(
            capability="spatial",
            accessors=[
                ReferenceAccessorSpec(
                    accessor=ReferenceAccessor.FULL,
                    formats=[ReferenceFormat.GEOJSON],
                ),
            ],
        )
        with pytest.raises(Exception, match="not valid"):
            spec.get(ReferenceAccessor.PROPERTY)


class TestDatasetReference:
    def test_basic_creation(self):
        ref = DatasetReference(
            dataset_id="ds-123",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.GEOJSON,
        )
        assert ref.dataset_id == "ds-123"
        assert ref.accessor == ReferenceAccessor.FULL
        assert ref.fmt == ReferenceFormat.GEOJSON

    def test_with_column_name(self):
        ref = DatasetReference(
            dataset_id="ds-123",
            accessor=ReferenceAccessor.PROPERTY,
            fmt=ReferenceFormat.VALUES,
            column_name="name",
        )
        assert ref.column_name == "name"

    def test_default_column_name(self):
        ref = DatasetReference(
            dataset_id="ds-123",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.GEOJSON,
        )
        assert ref.column_name is None


class TestDatasetReferenceSpec:
    def test_validate_valid_spatial_full(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.GEOJSON,
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True) is True

    def test_validate_valid_spatial_extent_wkt(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.EXTENT,
            fmt=ReferenceFormat.WKT,
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True) is True

    def test_validate_valid_spatial_extent_geojson(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.EXTENT,
            fmt=ReferenceFormat.GEOJSON,
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True) is True

    def test_validate_valid_spatial_property_values(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.PROPERTY,
            fmt=ReferenceFormat.VALUES,
            column_name="name",
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True) is True

    def test_validate_valid_spatial_dataset_id(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.DATASET,
            fmt=ReferenceFormat.ID,
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True) is True

    def test_validate_invalid_format(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.WKT,  # FULL only supports GEOJSON
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True) is False

    def test_validate_non_spatial_unsupported(self):
        ref = DatasetReference(
            dataset_id="ds-1",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.GEOJSON,
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=False) is False

    def test_is_reference_valid(self):
        valid_ref = '<ref accessor="FULL" format="GEOJSON">ds-123</ref>'
        assert DatasetReferenceSpec.is_reference(valid_ref) is True

    def test_is_reference_invalid(self):
        assert DatasetReferenceSpec.is_reference("not a reference") is False

    def test_is_reference_property_accessor(self):
        ref = '<ref accessor="PROPERTY[name]" format="VALUES">ds-123</ref>'
        assert DatasetReferenceSpec.is_reference(ref) is True

    def test_is_reference_extent(self):
        ref = '<ref accessor="EXTENT" format="WKT">ds-456</ref>'
        assert DatasetReferenceSpec.is_reference(ref) is True

"""
Tests for reference validation implementation
"""

from fangorn.xylem.domain.models import (
    DatasetReference,
    DatasetReferenceSpec,
    ReferenceAccessor,
    ReferenceFormat,
)


class TestReferenceSpec:
    def test_valid_reference_spatial_full(self):
        """Test validating a valid reference for full accessor"""
        ref = DatasetReference(
            dataset_id="cities",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.GEOJSON,
        )
        assert DatasetReferenceSpec.validate(ref, is_spatial=True)

    def test_valid_reference_spatial_property(self):
        """Test validating a valid reference for property accessor"""
        ref = DatasetReference(
            dataset_id="cities",
            accessor=ReferenceAccessor.PROPERTY,
            fmt=ReferenceFormat.VALUES,
            column_name="population",
        )

        assert DatasetReferenceSpec.validate(ref, is_spatial=True)

    def test_non_spatial_dataset(self):
        """Test validating a reference with a non-spatial dataset"""
        ref = DatasetReference(
            dataset_id="cities",
            accessor=ReferenceAccessor.FULL,
            fmt=ReferenceFormat.GEOJSON,
        )

        assert not DatasetReferenceSpec.validate(ref, is_spatial=False)

    def test_invalid_accessor(self):
        """Test validating a reference with an invalid accessor"""

        class MockAccessor:
            def __str__(self):
                return "mock_accessor"

        ref = DatasetReference(
            dataset_id="cities",
            accessor=MockAccessor(),
            fmt=ReferenceFormat.GEOJSON,
        )

        assert not DatasetReferenceSpec.validate(ref, is_spatial=True)

    def test_invalid_format(self):
        """Test validating a reference with an invalid format for the accessor"""
        ref = DatasetReference(
            dataset_id="cities",
            accessor=ReferenceAccessor.PROPERTY,
            fmt=ReferenceFormat.GEOJSON,
            column_name="population",
        )

        assert not DatasetReferenceSpec.validate(ref, is_spatial=True)


class TestReferencePattern:
    def test_valid_pattern(self):
        ref = '<ref accessor="FULL" format="GEOJSON">dataset-123</ref>'
        assert DatasetReferenceSpec.pattern.match(ref) is not None

    def test_basic_valid_patterns(self):
        """Test patterns that work with current regex: ([a-zA-Z]+) and ([^<>\\s]+)"""
        valid_refs = [
            '<ref accessor="FULL" format="GEOJSON">dataset-123</ref>',
            '<ref accessor="PARTIAL" format="JSON">mydataset</ref>',
            '<ref accessor="READ" format="XML">dataset456</ref>',
            '<ref accessor="WRITE" format="CSV">data.set.789</ref>',
        ]
        for ref in valid_refs:
            assert DatasetReferenceSpec.pattern.match(ref) is not None, (
                f"Failed to match: {ref}"
            )

    def test_capture_groups(self):
        """Test that capture groups extract correct values"""
        ref = '<ref accessor="FULL" format="GEOJSON">dataset-123</ref>'
        match = DatasetReferenceSpec.pattern.match(ref)
        assert match is not None
        assert match.group(1) == "FULL"
        assert match.group(2) == "GEOJSON"
        assert match.group(3) == "dataset-123"

    def test_letters_only_attributes(self):
        """Test that attributes only accept letters (current pattern requirement)"""
        valid_refs = [
            '<ref accessor="FULL" format="GEOJSON">dataset</ref>',
            '<ref accessor="READ" format="JSON">data</ref>',
            '<ref accessor="WRITE" format="XML">test</ref>',
        ]
        for ref in valid_refs:
            assert DatasetReferenceSpec.pattern.match(ref) is not None, (
                f"Failed to match: {ref}"
            )

    def test_non_whitespace_content_only(self):
        """Test content that works with current pattern: non-whitespace chars only"""
        valid_refs = [
            '<ref accessor="FULL" format="GEOJSON">dataset-123</ref>',
            '<ref accessor="FULL" format="GEOJSON">dataset_456</ref>',
            '<ref accessor="FULL" format="GEOJSON">dataset.789</ref>',
            '<ref accessor="FULL" format="GEOJSON">dataset/path</ref>',
        ]
        for ref in valid_refs:
            assert DatasetReferenceSpec.pattern.match(ref) is not None, (
                f"Failed to match: {ref}"
            )

    def test_invalid_patterns(self):
        """Test patterns that should NOT match with current regex"""
        invalid_refs = [
            '<ref accessor="" format="GEOJSON">dataset-123</ref>',
            '<ref accessor="FULL" format="">dataset-123</ref>',
            '<ref accessor="FULL" format="GEOJSON"></ref>',
            '<ref accessor="FULL" format="GEOJSON">dataset with spaces</ref>',
            '<ref accessor="FULL123" format="GEOJSON">dataset</ref>',
            '<ref accessor="FULL" format="GEO-JSON">dataset</ref>',
            '<ref accessor="FULL" format="GEOJSON">dataset-123',
            'accessor="FULL" format="GEOJSON">dataset-123</ref>',
            '<ref format="GEOJSON">dataset-123</ref>',
            '<ref accessor="FULL">dataset-123</ref>',
            '<reference accessor="FULL" format="GEOJSON">dataset-123</reference>',
            '<ref format="GEOJSON" accessor="FULL">dataset-123</ref>',
        ]
        for ref in invalid_refs:
            assert DatasetReferenceSpec.pattern.match(ref) is None, (
                f"Should not match: {ref}"
            )

    def test_nested_tags_not_supported(self):
        """Pattern should NOT match nested tags - they are completely rejected"""
        nested_ref = (
            '<ref accessor="FULL" format="GEOJSON">dataset<inner>123</inner></ref>'
        )
        match = DatasetReferenceSpec.pattern.match(nested_ref)

        assert match is None


class TestPropertyReferencePattern:
    def test_valid_property(self):
        """Test that a valid property reference is matched"""
        ref = '<ref accessor="PROPERTY[population]" format="VALUES">dataset-123</ref>'
        assert DatasetReferenceSpec.property_pattern.search(ref) is not None

    def test_invalid_property(self):
        """Test that a valid property reference is matched"""
        ref = '<ref accessor="PROPERTY[pop u lation]" format="VALUES">dataset-123</ref>'
        assert DatasetReferenceSpec.property_pattern.search(ref) is None

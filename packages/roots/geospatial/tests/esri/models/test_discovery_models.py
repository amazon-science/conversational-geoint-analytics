"""
Basic tests to verify the data models work correctly.
Run this from the esri_config_generator directory.
"""

from fangorn.roots.geospatial.esri.models.discovery import (
    FieldDefinition,
    FieldType,
    GeometryType,
    LayerInfo,
    ServiceInfo,
)


def test_service_info_creation():
    """Test creating a ServiceInfo instance."""
    service = ServiceInfo(
        name="TestService",
        url="https://services.arcgis.com/test/FeatureServer",
        type="Feature Service",
    )
    assert service.name == "TestService"
    assert str(service.url) == "https://services.arcgis.com/test/FeatureServer"
    assert service.type == "Feature Service"


def test_field_definition_creation():
    """Test creating a FieldDefinition instance."""
    field = FieldDefinition(
        name="OBJECTID", type=FieldType.OID, alias="Object ID", nullable=False
    )
    assert field.name == "OBJECTID"
    assert field.type == FieldType.OID
    assert field.alias == "Object ID"
    assert field.nullable is False


def test_layer_info_creation():
    """Test creating a LayerInfo instance."""
    layer = LayerInfo(
        id=0,
        name="Test Layer",
        type="Feature Layer",
        geometry_type=GeometryType.POINT,
    )

    assert layer.id == 0
    assert layer.name == "Test Layer"
    assert layer.geometry_type == GeometryType.POINT


if __name__ == "__main__":
    # Run basic tests
    test_service_info_creation()
    test_field_definition_creation()
    test_layer_info_creation()
    print("All basic model tests passed!")

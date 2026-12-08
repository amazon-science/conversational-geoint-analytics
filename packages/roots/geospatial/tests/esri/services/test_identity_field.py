"""Tests for ToolRegistrationManager.get_object_id_field.

The identity column is a declaration read from ArcGIS discovery metadata
(the field typed ``esriFieldTypeOID`` / ``esriFieldTypeGlobalID``) —
never a name-based guess.
"""

from fangorn.roots.geospatial.esri.models.discovery import (
    FieldDefinition,
    FieldType,
    LayerInfo,
    ServiceInfo,
    ServiceMetadata,
)
from fangorn.roots.geospatial.esri.services.tool_manager import ToolRegistrationManager


def _metadata(layers: list[LayerInfo]) -> ServiceMetadata:
    return ServiceMetadata(
        service_info=ServiceInfo(
            name="TestService",
            url="https://example.com/arcgis/rest/services/Test/FeatureServer",
            type="FeatureServer",
        ),
        layers=layers,
        processed_successfully=True,
    )


def _layer(layer_id: int, fields: list[FieldDefinition]) -> LayerInfo:
    return LayerInfo(
        id=layer_id, name=f"layer{layer_id}", type="Feature Layer", fields=fields
    )


def _manager_with(metadata: ServiceMetadata) -> ToolRegistrationManager:
    manager = ToolRegistrationManager()
    manager.registered_tools["tool_a"] = metadata
    return manager


class TestGetObjectIdField:
    def test_resolves_oid_field_name(self):
        manager = _manager_with(
            _metadata([
                _layer(
                    0,
                    [
                        FieldDefinition(name="ESRI_OID", type=FieldType.OID),
                        FieldDefinition(name="name", type=FieldType.STRING),
                    ],
                ),
            ])
        )
        assert manager.get_object_id_field("tool_a", 0) == "ESRI_OID"

    def test_global_id_preferred_over_oid(self):
        manager = _manager_with(
            _metadata([
                _layer(
                    0,
                    [
                        FieldDefinition(name="OBJECTID", type=FieldType.OID),
                        FieldDefinition(name="GlobalID", type=FieldType.GLOBAL_ID),
                    ],
                ),
            ])
        )
        assert manager.get_object_id_field("tool_a", 0) == "GlobalID"

    def test_matches_requested_layer(self):
        manager = _manager_with(
            _metadata([
                _layer(0, [FieldDefinition(name="OID_A", type=FieldType.OID)]),
                _layer(3, [FieldDefinition(name="OID_B", type=FieldType.OID)]),
            ])
        )
        assert manager.get_object_id_field("tool_a", 3) == "OID_B"

    def test_unknown_layer_returns_none(self):
        manager = _manager_with(
            _metadata([_layer(0, [FieldDefinition(name="OID", type=FieldType.OID)])])
        )
        assert manager.get_object_id_field("tool_a", 99) is None

    def test_no_identity_field_returns_none(self):
        manager = _manager_with(
            _metadata([
                _layer(0, [FieldDefinition(name="name", type=FieldType.STRING)]),
            ])
        )
        assert manager.get_object_id_field("tool_a", 0) is None

    def test_unknown_tool_returns_none(self):
        manager = ToolRegistrationManager()
        assert manager.get_object_id_field("nope", 0) is None

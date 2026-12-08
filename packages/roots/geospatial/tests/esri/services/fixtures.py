"""
Test fixtures and mock data factories for discovery tests.

This module provides reusable test data factories and mock responses
that simulate ArcGIS REST API responses for testing purposes.
"""

from typing import Any

from fangorn.roots.geospatial.esri.models.discovery import ServiceInfo


class TestDataFactory:
    """Factory for creating test data objects."""

    @staticmethod
    def create_service_info(
        name: str = "TestService",
        service_type: str = "FeatureServer",
        folder: str = None,
    ) -> ServiceInfo:
        """Create a test ServiceInfo object."""
        base_url = "https://services.arcgis.com/P3ePLMYs2RVChkJx/arcgis/rest/services"

        if folder:
            url = f"{base_url}/{folder}/{name}/{service_type}"
        else:
            url = f"{base_url}/{name}/{service_type}"

        return ServiceInfo(name=name, url=url, type=service_type, folder=folder)

    @staticmethod
    def create_multiple_services(count: int) -> list[ServiceInfo]:
        """Create multiple test ServiceInfo objects."""
        services = []
        for i in range(count):
            service = TestDataFactory.create_service_info(
                name=f"TestService{i:03d}", service_type="FeatureServer"
            )
            services.append(service)
        return services


class MockArcGISResponses:
    """Factory for creating mock ArcGIS REST API responses."""

    @staticmethod
    def services_endpoint_response() -> dict[str, Any]:
        """Create a mock services endpoint response."""
        return {
            "currentVersion": 10.8,
            "folders": [],
            "services": [
                {"name": "TestService1", "type": "FeatureServer"},
                {"name": "TestService2", "type": "FeatureServer"},
                {"name": "MapService1", "type": "MapServer"},
            ],
        }

    @staticmethod
    def feature_service_response() -> dict[str, Any]:
        """Create a mock feature service response."""
        return {
            "currentVersion": 10.8,
            "serviceDescription": "Test feature service",
            "hasVersionedData": False,
            "supportsDisconnectedEditing": False,
            "hasStaticData": False,
            "maxRecordCount": 2000,
            "supportedQueryFormats": "JSON, geoJSON",
            "capabilities": "Query,Create,Update,Delete",
            "description": "Test service for testing",
            "copyrightText": "Test Copyright",
            "spatialReference": {"wkid": 4326, "latestWkid": 4326},
            "initialExtent": {
                "xmin": -180,
                "ymin": -90,
                "xmax": 180,
                "ymax": 90,
                "spatialReference": {"wkid": 4326},
            },
            "fullExtent": {
                "xmin": -180,
                "ymin": -90,
                "xmax": 180,
                "ymax": 90,
                "spatialReference": {"wkid": 4326},
            },
            "layers": [
                {
                    "id": 0,
                    "name": "TestLayer",
                    "parentLayerId": -1,
                    "defaultVisibility": True,
                    "subLayerIds": None,
                }
            ],
            "tables": [],
        }

    @staticmethod
    def layer_response() -> dict[str, Any]:
        """Create a mock layer response."""
        return {
            "currentVersion": 10.8,
            "id": 0,
            "name": "TestLayer",
            "type": "Feature Layer",
            "description": "Test layer",
            "geometryType": "esriGeometryPoint",
            "minScale": 0,
            "maxScale": 0,
            "defaultVisibility": True,
            "extent": {
                "xmin": -180,
                "ymin": -90,
                "xmax": 180,
                "ymax": 90,
                "spatialReference": {"wkid": 4326},
            },
            "hasAttachments": False,
            "htmlPopupType": "esriServerHTMLPopupTypeAsHTMLText",
            "displayField": "NAME",
            "typeIdField": None,
            "fields": [
                {
                    "name": "OBJECTID",
                    "type": "esriFieldTypeOID",
                    "alias": "OBJECTID",
                    "domain": None,
                    "editable": False,
                    "nullable": False,
                },
                {
                    "name": "NAME",
                    "type": "esriFieldTypeString",
                    "alias": "Name",
                    "length": 255,
                    "domain": None,
                    "editable": True,
                    "nullable": True,
                },
            ],
            "indexes": [],
            "relationships": [],
            "capabilities": "Query,Update,Create,Delete",
        }

    @staticmethod
    def error_response(code: int = 400, message: str = "Bad Request") -> dict[str, Any]:
        """Create a mock error response."""
        return {
            "error": {
                "code": code,
                "message": message,
                "details": ["Error details"],
            }
        }

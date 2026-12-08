"""Tests that generated ESRI tool names fit the qualified-name limit."""

from fangorn.heartwood.utils.naming import MAX_TOOL_NAME_LENGTH, validate_tool_name
from fangorn.roots.geospatial.esri.models.discovery import ServiceInfo, ServiceMetadata
from fangorn.roots.geospatial.esri.services import ToolRegistrationManager

SERVER_ID = "roots-geospatial-esri-1"


def _service(name: str, slug: str) -> ServiceMetadata:
    return ServiceMetadata(
        service_info=ServiceInfo(
            name=name,
            url=f"https://services.arcgis.com/x/rest/services/{slug}/FeatureServer",
            type="FeatureServer",
        ),
        processed_successfully=True,
    )


class TestEsriToolNameLength:
    def test_long_service_name_fits(self):
        manager = ToolRegistrationManager(server_id=SERVER_ID)
        service = _service("USA_Structures_Building_Footprints_" * 3, "long")

        name = manager.generate_tool_metadata(service)["name"]

        assert len(f"{SERVER_ID}_{name}") <= MAX_TOOL_NAME_LENGTH
        assert validate_tool_name(name)

    def test_name_is_stable_across_managers(self):
        service = _service("USA_Structures_Building_Footprints_" * 3, "long")

        first = ToolRegistrationManager(server_id=SERVER_ID).generate_tool_name(service)
        second = ToolRegistrationManager(server_id=SERVER_ID).generate_tool_name(
            service
        )

        assert first == second

    def test_colliding_services_get_distinct_names(self):
        manager = ToolRegistrationManager(server_id=SERVER_ID)
        a = _service("Hurricanes", "a")
        b = _service("Hurricanes", "b")

        names = [manager.generate_tool_metadata(s)["name"] for s in (a, b)]

        assert names == ["Hurricanes", "Hurricanes2"]
        assert manager.get_service_url("Hurricanes2") == str(b.service_info.url)

    def test_regenerating_one_service_keeps_its_name(self):
        manager = ToolRegistrationManager(server_id=SERVER_ID)
        service = _service("Hurricanes", "a")

        assert manager.generate_tool_metadata(service)["name"] == "Hurricanes"
        assert manager.generate_tool_metadata(service)["name"] == "Hurricanes"

"""The ESRI query tool hands storage the cap it fetched under.

ESRI takes no per-call override: every query fetches the server's configured
``max_output``, so that is the cap a result can land on and the one storage needs
in order to declare the result truncated. A fetch bounded by one number and a
notice checking another would hedge the wrong results.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

CAP = 250


@pytest.fixture(autouse=True)
def _esri_env(monkeypatch):
    """``fangorn.roots.geospatial.esri.app`` builds its config at import, so the env must be set
    before it is imported — and only for this test, since a sibling asserts a
    missing endpoint raises."""
    monkeypatch.setenv("ROOTS_ESRI_SERVER_NAME", "esri-test")
    monkeypatch.setenv(
        "ROOTS_ESRI_SERVICES_ENDPOINT",
        "https://services.arcgis.com/test/rest/services",
    )
    monkeypatch.setenv("ROOTS_ESRI_WARDEN_URL", "http://localhost:8001")
    monkeypatch.setenv("ROOTS_ESRI_S3_BUCKET", "test-bucket")


def _register() -> tuple[object, object]:
    """Register the dynamic query tool against a fake app and return it."""
    from fangorn.roots.geospatial.esri import app as esri_app
    from fangorn.roots.geospatial.esri.models.discovery import (
        ServiceInfo,
        ServiceMetadata,
    )
    from fangorn.roots.geospatial.esri.services import ToolRegistrationManager

    manager = ToolRegistrationManager(max_output=CAP)
    tool_metadata = manager.generate_tool_metadata(
        ServiceMetadata(
            service_info=ServiceInfo(
                name="Test_Service",
                url="https://services.arcgis.com/test/Test_Service/FeatureServer",
                type="FeatureServer",
            ),
            processed_successfully=True,
        )
    )
    registered: dict = {}

    def _decorator(**_kwargs):
        def _wrap(fn):
            registered["fn"] = fn
            return fn

        return _wrap

    app = MagicMock()
    app.tool.side_effect = _decorator
    esri_app.register_dynamic_tool(
        app=app,
        tool_metadata=tool_metadata,
        tool_manager=manager,
        service=MagicMock(),
        storage=MagicMock(),
    )
    return registered["fn"], esri_app


class TestTheCapReachesStorage:
    @pytest.mark.asyncio
    async def test_the_query_tool_hands_over_the_server_cap(self):
        tool, esri_app = _register()

        with (
            patch.object(
                esri_app, "stream_pages_to_storage", AsyncMock(return_value=[])
            ) as stream,
            patch.object(esri_app, "require_request_context", MagicMock()),
            patch.object(
                esri_app,
                "read_client_ctx",
                MagicMock(return_value={"tool_call": {"tool_call_id": "tc-1"}}),
            ),
        ):
            # Passed explicitly: calling the undecorated function leaves
            # pydantic Field defaults as FieldInfo objects.
            await tool(
                MagicMock(),
                layer=0,
                location="POINT(0 0)",
                where_clause=None,
                result_name=None,
            )

        assert stream.await_args.kwargs["row_cap"] == CAP

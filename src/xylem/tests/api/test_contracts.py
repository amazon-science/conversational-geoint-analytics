"""Tests for the wire-contract endpoint (contracts.py).

GET /contracts/workspace-ref exists to anchor heartwood's WorkspaceRef
model into the OpenAPI spec — client codegen and the openapi-codegen-check
pre-commit hook depend on the schema being present and carrying the source
fields consumers derive capabilities from. These tests are the explicit
regression guard: the UI's generated-type binding would catch the schema
VANISHING, but not a corrupted one (a renamed/dropped source field that
still resolves to some shape).
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.xylem.api.rest.routes.contracts import router


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    return TestClient(app)


class TestWorkspaceRefContractRoute:
    def test_returns_a_valid_example_ref(self):
        response = _client().get("/api/v1/contracts/workspace-ref")

        assert response.status_code == 200
        ref = response.json()["ref"]
        assert ref["id"] == "example"
        assert ref["structure"] == "structured"
        assert ref["mime_type"] == "application/vnd.apache.parquet"
        assert ref["table_name"] == "example"

    def test_workspace_ref_schema_exposed_in_openapi(self):
        """The schema must appear in components.schemas — codegen's anchor."""
        response = _client().get("/openapi.json")

        assert response.status_code == 200
        schemas = response.json()["components"]["schemas"]
        assert "WorkspaceRef" in schemas

        # The source fields capability derivation depends on must be present
        # — a heartwood rename/drop that still produces "a" schema is exactly
        # the drift this endpoint exists to surface.
        props = schemas["WorkspaceRef"]["properties"]
        for field in (
            "id",
            "structure",
            "mime_type",
            "table_name",
            "table_format",
            "dimensions",
            "annotations",
            "parent_dataset_ids",
        ):
            assert field in props, f"WorkspaceRef schema missing {field}"

        # The denormalized capability bag must NOT come back.
        assert "capabilities" not in props

"""Tests for SDKToolInvoker.coerce_ref — input normalization."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import WorkspaceObject, WorkspaceRef


@pytest.fixture()
def invoker():
    gateway = MagicMock()
    loop = asyncio.new_event_loop()
    return SDKToolInvoker(gateway=gateway, loop=loop)


class TestCoerceRefStringID:
    def test_non_empty_string_passes_through(self, invoker):
        assert invoker.coerce_ref("ds-abc") == "ds-abc"

    def test_empty_string_raises(self, invoker):
        with pytest.raises(ValueError, match="empty"):
            invoker.coerce_ref("")

    def test_none_raises(self, invoker):
        with pytest.raises(ValueError, match="None"):
            invoker.coerce_ref(None)


class TestCoerceRefPydantic:
    def test_workspace_ref_dumps_to_dict(self, invoker):
        ref = WorkspaceRef(
            id="ds-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_name="data",
        )
        result = invoker.coerce_ref(ref)
        assert isinstance(result, dict)
        assert result["id"] == "ds-1"
        # exclude_none should drop None-valued fields
        assert "title" not in result or result["title"] is not None

    def test_workspace_object_dumps_to_dict(self, invoker):
        obj = WorkspaceObject(
            id="ds-2",
            workspace_id="ws-1",
            title="Test Object",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/ds-2.parquet",
            table_name="data",
        )
        result = invoker.coerce_ref(obj)
        assert isinstance(result, dict)
        assert result["id"] == "ds-2"
        assert result["location"] == "s3://b/ds-2.parquet"


class TestCoerceRefDict:
    def test_dict_with_id_passes_through(self, invoker):
        d = {"id": "ds-3", "location": "s3://b/x.parquet", "table_name": "t"}
        assert invoker.coerce_ref(d) == d

    def test_dict_without_id_raises(self, invoker):
        with pytest.raises(ValueError, match="id"):
            invoker.coerce_ref({"location": "s3://b/x.parquet"})

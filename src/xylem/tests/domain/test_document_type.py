"""Tests for DOCUMENT workspace object type support.

Tests WorkspaceObjectMeta, DocumentObject, factory creation, and
S3 key building for document objects.
"""

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta
from fangorn.xylem.domain.objects import (
    DatasetObjectFactory,
    DocumentObject,
)

# ── Fixtures ──────────────────────────────────────────────────────────


@pytest.fixture
def document_meta():
    """Provide document metadata."""
    return WorkspaceObjectMeta(
        id="doc-001",
        workspace_id="ws-test",
        source="create_artifact",
        structure=DataStructure.UNSTRUCTURED,
        title="Earthquake Report",
        description="Analysis of recent seismic activity",
        mime_type="text/markdown",
        language=None,
    )


@pytest.fixture
def code_meta():
    """Provide code document metadata."""
    return WorkspaceObjectMeta(
        id="doc-code-001",
        workspace_id="ws-test",
        source="create_artifact",
        structure=DataStructure.UNSTRUCTURED,
        title="Analysis Script",
        description="Python analysis script",
        mime_type="text/plain",
        language="python",
    )


@pytest.fixture
def markdown_content():
    return "# Earthquake Report\n\nMagnitude 4.2 detected near LA.\n"


@pytest.fixture
def python_content():
    return 'import pandas as pd\n\ndf = pd.read_csv("data.csv")\nprint(df.head())\n'


# ── WorkspaceObjectMeta ──────────────────────────────────────────────────


class TestDatasetMeta:
    """Tests for WorkspaceObjectMeta model."""

    def test_create_document_metadata(self, document_meta):
        assert document_meta.structure == DataStructure.UNSTRUCTURED
        assert document_meta.mime_type == "text/markdown"
        assert document_meta.language is None

    def test_document_not_tabular(self, document_meta):
        assert document_meta.is_queryable is False

    def test_document_not_queryable(self, document_meta):
        assert document_meta.structure.is_queryable is False

    def test_code_document_with_language(self, code_meta):
        assert code_meta.language == "python"
        assert code_meta.mime_type == "text/plain"

    def test_generate_info_includes_mime(self, document_meta):
        info = document_meta._generate_info()
        assert "<mime_type>text/markdown</mime_type>" in info

    def test_generate_info_includes_language(self, code_meta):
        info = code_meta._generate_info()
        assert "<language>python</language>" in info

    def test_default_status(self):
        meta = WorkspaceObjectMeta(
            id="doc-default",
            workspace_id="ws-test",
            source="test",
            structure=DataStructure.UNSTRUCTURED,
            title="Test",
        )
        assert meta.status == DatasetStatus.PENDING


# ── WorkspaceObjectMeta Factory ───────────────────────────────────────────────


class TestDatasetMetaFactory:
    """Tests for WorkspaceObjectMeta() with DOCUMENT type."""

    def test_create_returns_document_metadata(self):
        meta = WorkspaceObjectMeta(
            id="doc-factory",
            workspace_id="ws-test",
            source="test",
            structure=DataStructure.UNSTRUCTURED,
            title="Factory Doc",
            mime_type="text/html",
        )
        assert isinstance(meta, WorkspaceObjectMeta)
        assert meta.structure == DataStructure.UNSTRUCTURED
        assert meta.mime_type == "text/html"

    def test_from_json_document(self):
        meta = WorkspaceObjectMeta(
            id="doc-json",
            workspace_id="ws-test",
            source="test",
            structure=DataStructure.UNSTRUCTURED,
            title="JSON Doc",
            mime_type="text/markdown",
            language="markdown",
        )
        json_str = meta.model_dump_json()
        restored = WorkspaceObjectMeta.model_validate_json(json_str)
        assert isinstance(restored, WorkspaceObjectMeta)
        assert restored.mime_type == "text/markdown"
        assert restored.language == "markdown"

    def test_from_json_roundtrip_preserves_fields(self):
        meta = WorkspaceObjectMeta(
            id="doc-rt",
            workspace_id="ws-test",
            source="create_artifact",
            structure=DataStructure.UNSTRUCTURED,
            title="Roundtrip",
            description="Test roundtrip",
            mime_type="image/svg+xml",
            language="svg",
        )
        json_str = meta.model_dump_json()
        restored = WorkspaceObjectMeta.model_validate_json(json_str)
        assert isinstance(restored, WorkspaceObjectMeta)
        assert restored.language == "svg"
        assert restored.mime_type == "image/svg+xml"


# ── DocumentObject ────────────────────────────────────────────────────


class TestDocumentObject:
    """Tests for DocumentObject."""

    def test_create_from_string(self, document_meta, markdown_content):
        obj = DocumentObject(data=markdown_content, meta=document_meta)
        assert obj.data == markdown_content
        assert not obj.empty

    def test_create_from_bytes(self, document_meta):
        content = b"Binary content"
        obj = DocumentObject(data=content, meta=document_meta)
        assert obj.data == content
        assert not obj.empty

    def test_empty_content(self, document_meta):
        obj = DocumentObject(data="", meta=document_meta)
        assert obj.empty

    def test_write_returns_bytes(self, document_meta, markdown_content):
        obj = DocumentObject(data=markdown_content, meta=document_meta)
        written = obj.write()
        assert isinstance(written, bytes)
        assert written == markdown_content.encode("utf-8")

    def test_write_bytes_passthrough(self, document_meta):
        content = b"Already bytes"
        obj = DocumentObject(data=content, meta=document_meta)
        assert obj.write() == content

    def test_read_decodes_bytes(self):
        original = "Hello, World!"
        restored = DocumentObject.read(original.encode("utf-8"))
        assert restored == original

    def test_serialize(self, document_meta, markdown_content):
        obj = DocumentObject(data=markdown_content, meta=document_meta)
        serialized = obj.serialize()
        assert serialized["content"] == markdown_content

    def test_details_include_mime(self, document_meta, markdown_content):
        obj = DocumentObject(data=markdown_content, meta=document_meta)
        details = obj._build_details()
        assert "text/markdown" in details


# ── DatasetObjectFactory ──────────────────────────────────────────────


class TestDocumentObjectFactory:
    """Tests for DatasetObjectFactory DOCUMENT handling."""

    def test_factory_creates_document_object(self, document_meta, markdown_content):
        obj = DatasetObjectFactory.create(data=markdown_content, meta=document_meta)
        assert isinstance(obj, DocumentObject)
        assert obj.data == markdown_content

    def test_factory_creates_document_from_bytes(self, document_meta):
        content = b"Byte content"
        obj = DatasetObjectFactory.create(data=content, meta=document_meta)
        assert isinstance(obj, DocumentObject)

    def test_factory_sets_size_from_string(self, document_meta):
        content = "Hello"
        obj = DatasetObjectFactory.create(data=content, meta=document_meta)
        assert obj.meta.size == len(content.encode("utf-8"))

    def test_factory_sets_size_from_bytes(self, document_meta):
        content = b"Hello bytes"
        obj = DatasetObjectFactory.create(data=content, meta=document_meta)
        assert obj.meta.size == len(content)

    def test_factory_read_document(self):
        original = "Test content for reading"
        data = original.encode("utf-8")
        result = DatasetObjectFactory.read(DataStructure.UNSTRUCTURED, data)
        assert result == original

    def test_factory_coerces_generic_meta_to_document(self):
        """If meta is WorkspaceObjectMeta with UNSTRUCTURED structure, factory wraps as WorkspaceObjectMeta."""
        meta = WorkspaceObjectMeta(
            id="doc-generic",
            workspace_id="ws-test",
            source="test",
            structure=DataStructure.UNSTRUCTURED,
            title="Generic",
        )
        obj = DatasetObjectFactory.create(data="content", meta=meta)
        assert isinstance(obj, DocumentObject)
        assert isinstance(obj.meta, WorkspaceObjectMeta)


# ── DataStructure properties ─────────────────────────────────────────


class TestDataStructureProperties:
    """Tests for DataStructure enum properties."""

    def test_unstructured_not_queryable(self):
        assert DataStructure.UNSTRUCTURED.is_queryable is False

    def test_blob_is_processable(self):
        assert DataStructure.BLOB.is_processable is True

    def test_structured_is_queryable(self):
        assert DataStructure.STRUCTURED.is_queryable is True

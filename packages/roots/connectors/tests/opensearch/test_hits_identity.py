"""Row identity for the OpenSearch connector's written frames.

Standard OpenSearch gives every hit an ``_id`` that is unique within the
index, and ``hits_to_geodataframe`` materializes it as ``record_id`` — so the
search and Lucene tools declare that column. The ``get_params`` response
format is a different API shape (``feed.entry``) with no ``_id``; there
``record_id`` falls back to the operator-configured ``id_field``, which the
source does not guarantee is present on every entry, so nothing is declared.

The field-listing tools (DiscoverFields) describe an index mapping rather
than documents and declare no identity at all.
"""

from __future__ import annotations

import os

os.environ.setdefault("ROOTS_OPENSEARCH_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_OPENSEARCH_WARDEN_URL", "http://warden:8010")
os.environ.setdefault("ROOTS_OPENSEARCH_ENDPOINT_URL", "http://opensearch:9200")
os.environ.setdefault("ROOTS_OPENSEARCH_KMS_REGION", "us-east-1")

from fangorn.roots.connectors.opensearch import server  # noqa: E402
from fangorn.roots.connectors.opensearch.models.record import hits_to_geodataframe  # noqa: E402

_FIELDS = {
    "geo_field": "geometry",
    "time_field": "timestamp",
    "type_field": "productType",
    "id_field": "docId",
}


class TestHitsIdentityColumn:
    def test_declares_record_id_for_standard_opensearch(self, monkeypatch):
        monkeypatch.setattr(server.config, "response_format", "opensearch")
        assert server._hits_identity_column() == "record_id"

    def test_declares_nothing_for_get_params_format(self, monkeypatch):
        monkeypatch.setattr(server.config, "response_format", "get_params")
        assert server._hits_identity_column() is None


class TestRecordIdMaterialization:
    """The declaration is only honest if the column really is written."""

    def test_hit_id_becomes_the_record_id_column(self):
        hits = [
            {"_id": "doc-1", "_source": {"productType": "A"}},
            {"_id": "doc-2", "_source": {"productType": "B"}},
        ]
        gdf = hits_to_geodataframe(hits, **_FIELDS)
        assert "record_id" in gdf.columns
        assert list(gdf["record_id"]) == ["doc-1", "doc-2"]

    def test_raw_entries_without_id_fall_back_to_the_id_field(self):
        """The get_params shape — hence no declaration for that format."""
        entries = [{"docId": "e-1"}, {"other": "no id here"}]
        gdf = hits_to_geodataframe(entries, **_FIELDS)
        assert list(gdf["record_id"]) == ["e-1", ""]

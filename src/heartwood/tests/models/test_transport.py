"""Tests for heartwood transport models."""

from fangorn.heartwood.models.client import ClientInfo
from fangorn.heartwood.models.transport import FangornMetadata, FangornTransportMetadata


class TestFangornTransportMetadata:
    def test_basic_creation(self):
        meta = FangornTransportMetadata(
            client_session_id="sess-123",
            client_thread_id="thread-456",
            client_info=ClientInfo(client_id="user-789"),
        )
        assert meta.client_session_id == "sess-123"
        assert meta.client_thread_id == "thread-456"
        assert meta.client_info.client_id == "user-789"

    def test_default_metadata(self):
        meta = FangornTransportMetadata(
            client_session_id="sess-123",
            client_thread_id="thread-456",
            client_info=ClientInfo(client_id="user-789"),
        )
        assert meta.metadata is None

    def test_with_metadata(self):
        meta = FangornTransportMetadata(
            client_session_id="sess-123",
            client_thread_id="thread-456",
            client_info=ClientInfo(client_id="user-789"),
            metadata={"key": "value"},
        )
        assert meta.metadata == {"key": "value"}


class TestFangornMetadata:
    def test_typed_dict_creation(self):
        meta: FangornMetadata = {
            "client_session_id": "sess-123",
            "client_thread_id": "thread-456",
        }
        assert meta["client_session_id"] == "sess-123"

    def test_typed_dict_with_all_fields(self):
        meta: FangornMetadata = {
            "client_session_id": "sess-123",
            "client_thread_id": "thread-456",
            "client_info": {"client_id": "user-789"},
            "tool_call": {"tool_name": "GetFeatures"},
        }
        assert meta["tool_call"]["tool_name"] == "GetFeatures"

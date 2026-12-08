"""Tests for heartwood session model."""

import pytest

from fangorn.heartwood.enums import SessionStatus
from fangorn.heartwood.models import Message, Session
from fangorn.heartwood.models.client import ClientInfo


@pytest.fixture
def client_info():
    """Provide a client info fixture."""
    return ClientInfo(client_id="user-123", name="Test User")


@pytest.fixture
def session(client_info):
    """Provide a session fixture."""
    return Session(
        session_id="sess-abc",
        client_info=client_info,
    )


class TestSession:
    def test_basic_creation(self, session):
        assert session.session_id == "sess-abc"
        assert session.status == SessionStatus.ACTIVE
        assert session.messages == []

    def test_default_metadata(self, session):
        assert session.metadata == {}

    def test_timestamps_populated(self, session):
        assert session.created_at is not None
        assert session.updated_at is not None
        assert session.last_activity_at is not None

    def test_add_message(self, session):
        msg = Message.user("Hello")
        session.add_message(msg)
        assert len(session.messages) == 1
        assert session.messages[0].content == "Hello"

    def test_add_message_updates_timestamps(self, session):
        original_updated = session.updated_at
        original_activity = session.last_activity_at

        msg = Message.user("Hello")
        session.add_message(msg)

        assert session.updated_at >= original_updated
        assert session.last_activity_at >= original_activity

    def test_add_multiple_messages(self, session):
        session.add_message(Message.user("Hello"))
        session.add_message(Message.assistant("Hi there"))
        session.add_message(Message.user("How are you?"))
        assert len(session.messages) == 3


class TestClientInfo:
    def test_basic_creation(self):
        info = ClientInfo(client_id="user-123")
        assert info.client_id == "user-123"
        assert info.name is None
        assert info.email is None
        assert info.organization is None

    def test_with_all_fields(self):
        info = ClientInfo(
            client_id="user-123",
            name="Test User",
            email="test@example.com",
            organization="Acme",
        )
        assert info.name == "Test User"
        assert info.email == "test@example.com"
        assert info.organization == "Acme"

    def test_frozen_model(self):
        info = ClientInfo(client_id="user-123")
        with pytest.raises(Exception):
            info.client_id = "different"

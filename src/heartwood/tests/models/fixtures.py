"""Shared pytest fixtures for Fangorn model tests."""

import pytest

from fangorn.heartwood.enums import SessionStatus
from fangorn.heartwood.models import (
    ClientInfo,
    DatasetLocation,
    Message,
    Session,
)


@pytest.fixture
def sample_client() -> ClientInfo:
    """Create a sample ClientInfo for testing."""
    return ClientInfo(
        client_id="test-client-123",
        name="Test User",
        email="test@example.com",
        organization="Test Org",
        metadata={"role": "analyst", "department": "engineering"},
    )


@pytest.fixture
def another_client() -> ClientInfo:
    """Create another ClientInfo for comparison tests."""
    return ClientInfo(
        client_id="test-client-456",
        name="Another User",
        email="another@example.com",
        organization="Another Org",
        metadata={"role": "admin"},
    )


@pytest.fixture
def sample_dataset_location() -> DatasetLocation:
    """Create a sample DatasetLocation for testing."""
    return DatasetLocation(
        uri="s3://test-bucket/datasets/sample.parquet",
        backend="s3",
        key="datasets/sample.parquet",
    )


@pytest.fixture
def sample_messages() -> list[Message]:
    """Create a list of sample Messages for testing."""
    return [
        Message.user("Hello, how can I analyze this data?"),
        Message.assistant(
            "I can help you analyze your data. What would you like to know?"
        ),
        Message.system("You are a helpful data analysis assistant."),
        Message.tool(
            content='{"result": "success"}',
            name="analyze_data",
            tool_call_id="call-123",
        ),
    ]


@pytest.fixture
def sample_session(sample_client: ClientInfo) -> Session:
    """Create a sample Session for testing."""
    return Session(
        session_id="session-123",
        client_info=sample_client,
        status=SessionStatus.ACTIVE,
        metadata={"project": "test", "version": "1.0"},
    )

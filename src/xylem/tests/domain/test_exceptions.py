"""Tests for xylem domain exceptions."""

from fangorn.heartwood.exceptions import ErrorCode, FangornError, NotFoundError
from fangorn.xylem.domain.exceptions import (
    DataUnavailableError,
    InvalidAccessorError,
    InvalidFormatError,
    InvocationError,
    ObjectExpiredException,
    ObjectNotFoundException,
    ReferenceError,
    ReferenceParseError,
    RegistryError,
    ServerNotFoundError,
    ServerUnreachableError,
    ToolNotFoundError,
)


class TestObjectNotFoundException:
    def test_default_message(self):
        error = ObjectNotFoundException()
        assert str(error) == "Object not found"
        assert error.error_code == ErrorCode.DATASET_NOT_FOUND

    def test_custom_message(self):
        error = ObjectNotFoundException("Custom not found")
        assert str(error) == "Custom not found"

    def test_is_not_found_error(self):
        error = ObjectNotFoundException()
        assert isinstance(error, NotFoundError)


class TestObjectExpiredException:
    def test_default_message(self):
        error = ObjectExpiredException()
        assert str(error) == "Object has expired"
        assert error.error_code == ErrorCode.DATA_UNAVAILABLE

    def test_custom_message(self):
        error = ObjectExpiredException("Dataset expired")
        assert str(error) == "Dataset expired"


class TestReferenceExceptions:
    def test_reference_error(self):
        error = ReferenceError("Ref error")
        assert isinstance(error, Exception)

    def test_invalid_accessor_error(self):
        error = InvalidAccessorError("Bad accessor")
        assert isinstance(error, ReferenceError)

    def test_invalid_format_error(self):
        error = InvalidFormatError("Bad format")
        assert isinstance(error, ReferenceError)

    def test_reference_parse_error(self):
        error = ReferenceParseError("Parse failed")
        assert isinstance(error, ReferenceError)


class TestServerNotFoundError:
    def test_message_includes_server_id(self):
        error = ServerNotFoundError("roots-geospatial-esri")
        assert "roots-geospatial-esri" in str(error)
        assert error.server_id == "roots-geospatial-esri"
        assert error.error_code == ErrorCode.SERVER_NOT_FOUND

    def test_details(self):
        error = ServerNotFoundError("roots-geospatial-esri")
        assert error.details["server_id"] == "roots-geospatial-esri"


class TestServerUnreachableError:
    def test_basic(self):
        error = ServerUnreachableError("roots-geospatial-esri")
        assert "roots-geospatial-esri" in str(error)
        assert error.server_id == "roots-geospatial-esri"
        assert error.error_code == ErrorCode.SERVER_UNREACHABLE

    def test_with_reason(self):
        error = ServerUnreachableError(
            "roots-geospatial-esri", reason="Connection timeout"
        )
        assert "Connection timeout" in str(error)
        assert error.reason == "Connection timeout"

    def test_without_reason(self):
        error = ServerUnreachableError("roots-geospatial-esri")
        assert error.reason is None


class TestToolNotFoundError:
    def test_without_server_id(self):
        error = ToolNotFoundError("GetFeatures")
        assert "GetFeatures" in str(error)
        assert error.tool_name == "GetFeatures"
        assert error.error_code == ErrorCode.TOOL_NOT_FOUND

    def test_with_server_id(self):
        error = ToolNotFoundError("GetFeatures", server_id="roots-geospatial-esri")
        assert "GetFeatures" in str(error)
        assert "roots-geospatial-esri" in str(error)
        assert error.server_id == "roots-geospatial-esri"


class TestInvocationError:
    def test_basic(self):
        error = InvocationError("GetFeatures", "roots-geospatial-esri")
        assert "GetFeatures" in str(error)
        assert "roots-geospatial-esri" in str(error)
        assert error.error_code == ErrorCode.INVOCATION_ERROR

    def test_with_reason(self):
        error = InvocationError(
            "GetFeatures", "roots-geospatial-esri", reason="Timeout"
        )
        assert "Timeout" in str(error)
        assert error.reason == "Timeout"

    def test_without_reason(self):
        error = InvocationError("GetFeatures", "roots-geospatial-esri")
        assert error.reason is None


class TestDataUnavailableError:
    def test_basic(self):
        error = DataUnavailableError("Data not accessible")
        assert str(error) == "Data not accessible"
        assert error.error_code == ErrorCode.DATA_UNAVAILABLE

    def test_is_registry_error(self):
        error = DataUnavailableError("Error")
        assert isinstance(error, RegistryError)
        assert isinstance(error, FangornError)

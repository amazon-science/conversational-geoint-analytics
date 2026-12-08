"""Tests for naming module."""

import pytest

from fangorn.heartwood.utils import (
    decode_qualified_name,
    encode_qualified_name,
    qualified_name_to_python_identifier,
    validate_server_id,
    validate_tool_name,
)


class TestValidateServerId:
    """Tests for validate_server_id function."""

    def test_valid_server_ids(self):
        """Test valid server IDs."""
        assert validate_server_id("test-server") is True
        assert validate_server_id("server123") is True
        assert validate_server_id("roots-geospatial-esri") is True
        assert validate_server_id("MyServer") is True

    def test_invalid_server_ids(self):
        """Test invalid server IDs."""
        assert validate_server_id("") is False
        assert validate_server_id("server.name") is False  # No dots allowed
        assert validate_server_id("server_name") is False  # No underscores allowed
        assert validate_server_id("server name") is False  # No spaces
        assert validate_server_id("server@name") is False  # No special chars
        assert validate_server_id("a" * 65) is False  # Too long


class TestValidateToolName:
    """Tests for validate_tool_name function."""

    def test_valid_tool_names(self):
        """Test valid tool names."""
        assert validate_tool_name("QueryData") is True
        assert validate_tool_name("querydata") is True
        assert validate_tool_name("Query123") is True
        assert validate_tool_name("GetFeatures") is True
        # Capability names are user-chosen snake_case / kebab-case identifiers.
        assert validate_tool_name("classify_weather") is True
        assert validate_tool_name("predict-trajectory") is True
        assert validate_tool_name("v1.2.classifier") is True

    def test_invalid_tool_names(self):
        """Test invalid tool names."""
        assert validate_tool_name("") is False
        assert validate_tool_name("tool name") is False  # No spaces
        assert validate_tool_name("tool@name") is False  # No @
        assert validate_tool_name("tool/name") is False  # No slashes
        assert validate_tool_name("a" * 65) is False  # Too long


class TestEncodeQualifiedName:
    """Tests for encode_qualified_name function."""

    def test_encode_simple(self):
        """Test encoding simple qualified name."""
        result = encode_qualified_name("test-server", "QueryData")
        assert result == "test-server_QueryData"

    def test_encode_with_numbers(self):
        """Test encoding with numbers in names."""
        result = encode_qualified_name("server123", "Query456")
        assert result == "server123_Query456"

    def test_encode_empty_server_id(self):
        """Test encoding with empty server_id raises error."""
        with pytest.raises(ValueError, match="server_id cannot be empty"):
            encode_qualified_name("", "tool")

    def test_encode_empty_tool_name(self):
        """Test encoding with empty tool_name raises error."""
        with pytest.raises(ValueError, match="tool_name cannot be empty"):
            encode_qualified_name("server", "")


class TestDecodeQualifiedName:
    """Tests for decode_qualified_name function."""

    def test_decode_simple(self):
        """Test decoding simple qualified name."""
        server_id, tool_name = decode_qualified_name("test-server_QueryData")
        assert server_id == "test-server"
        assert tool_name == "QueryData"

    def test_decode_with_numbers(self):
        """Test decoding with numbers in names."""
        server_id, tool_name = decode_qualified_name("server123_Query456")
        assert server_id == "server123"
        assert tool_name == "Query456"

    def test_decode_empty_string(self):
        """Test decoding empty string raises error."""
        with pytest.raises(ValueError, match="qualified_name cannot be empty"):
            decode_qualified_name("")

    def test_decode_no_underscore(self):
        """Test decoding name without underscore raises error."""
        with pytest.raises(ValueError, match="Invalid qualified name format"):
            decode_qualified_name("nounderscore")

    def test_decode_empty_server_id(self):
        """Test decoding with empty server_id raises error."""
        with pytest.raises(ValueError, match="Invalid qualified name format"):
            decode_qualified_name("_tool")

    def test_decode_empty_tool_name(self):
        """Test decoding with empty tool_name raises error."""
        with pytest.raises(ValueError, match="Invalid qualified name format"):
            decode_qualified_name("server_")


class TestQualifiedNameToPythonIdentifier:
    """Tests for qualified_name_to_python_identifier function."""

    def test_simple_conversion(self):
        """Test simple conversion."""
        result = qualified_name_to_python_identifier(
            "roots-geospatial-esri_QueryFeatures"
        )
        assert result == "roots_geospatial_esri_query_features"

    def test_with_hyphens(self):
        """Test conversion with hyphens."""
        result = qualified_name_to_python_identifier("my-server_getData")
        assert result == "my_server_get_data"

    def test_camel_case_conversion(self):
        """Test camelCase to snake_case conversion."""
        result = qualified_name_to_python_identifier("server_myTool")
        assert result == "server_my_tool"

    def test_starts_with_digit(self):
        """Test prepending underscore when starts with digit."""
        result = qualified_name_to_python_identifier("0_tool")
        assert result == "_0_tool"

    def test_empty_string(self):
        """Test empty string raises error."""
        with pytest.raises(ValueError, match="qualified_name cannot be empty"):
            qualified_name_to_python_identifier("")


class TestRoundTrip:
    """Tests for round-trip conversions."""

    def test_encode_decode_round_trip(self):
        """Test encode/decode round trip."""
        server_id = "test-server"
        tool_name = "QueryData"

        qualified = encode_qualified_name(server_id, tool_name)
        decoded_server, decoded_tool = decode_qualified_name(qualified)

        assert decoded_server == server_id
        assert decoded_tool == tool_name

    def test_round_trip_with_hyphens(self):
        """Test round trip with hyphens in server ID."""
        server_id = "roots-geospatial-esri"
        tool_name = "QueryFeatures"

        qualified = encode_qualified_name(server_id, tool_name)
        decoded_server, decoded_tool = decode_qualified_name(qualified)

        assert decoded_server == server_id
        assert decoded_tool == tool_name

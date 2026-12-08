"""Tool naming contract for MCP-compliant tool identification.

This module provides platform-wide contracts for tool name encoding/decoding,
validation, and Python identifier conversion. It has zero external dependencies
(only stdlib `re`), so any package can import it without pulling in MCP or
other dependencies.

The naming convention uses underscore-separated qualified names: `server-id_ToolName`
- server_id: Alphanumeric and hyphens only (A-Za-z0-9-), no underscores
- tool_name: Alphanumeric, underscore, dot, or hyphen (A-Za-z0-9_.-)

Tool names are permitted to contain underscores and hyphens so that user-
registered capabilities (``classify_weather``, ``predict-trajectory``) can
share the same registry as the built-in PascalCase tools without mangling.
The DB check constraint in ``xylem.mcp_tools`` enforces the same pattern,
so this validator is the source of truth at the API boundary.

This format is directly compatible with LLM tool naming constraints (e.g.,
Bedrock) — underscores and hyphens are permitted in tool names.
"""

import re

# Tool names mirror the DB CHECK constraint on xylem.mcp_tools.name.
SERVER_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")

MAX_SERVER_ID_LENGTH = 64
MAX_TOOL_NAME_LENGTH = 64

# The server that lists every registered capability, as "<server id>_<name>".
CAPABILITIES_SERVER_ID = "roots-mlops-capabilities"
MAX_CAPABILITY_NAME_LENGTH = MAX_TOOL_NAME_LENGTH - len(CAPABILITIES_SERVER_ID) - 1
"""Longest capability name the gateway can still list.

Its qualified tool name must fit ``MAX_TOOL_NAME_LENGTH``, and the gateway drops
a longer one with only a log line. roots-mlops-capabilities refuses a longer name at
registration and entmoot refuses it when a build is submitted.
"""


def validate_server_id(server_id: str) -> bool:
    """Validate server_id contains only allowed chars (no underscores).

    Server IDs must:
    - Contain only A-Za-z0-9- characters (no underscores or dots)
    - Be at most 64 characters long
    - Be non-empty

    Args:
        server_id: The server identifier to validate

    Returns:
        True if valid, False otherwise
    """
    if not server_id:
        return False
    return (
        bool(SERVER_ID_PATTERN.match(server_id))
        and len(server_id) <= MAX_SERVER_ID_LENGTH
    )


def validate_tool_name(tool_name: str) -> bool:
    """Validate tool_name contains only allowed characters.

    Tool names must:
    - Contain only A-Za-z0-9_.- characters
    - Be at most 64 characters long
    - Be non-empty

    Args:
        tool_name: The tool name to validate

    Returns:
        True if valid, False otherwise
    """
    if not tool_name:
        return False
    return (
        bool(TOOL_NAME_PATTERN.match(tool_name))
        and len(tool_name) <= MAX_TOOL_NAME_LENGTH
    )


def encode_qualified_name(server_id: str, tool_name: str) -> str:
    """Encode server_id and tool_name to qualified name format.

    Creates a qualified name in the format `server-id_ToolName`.
    This format is directly compatible with LLM tool naming constraints.

    Args:
        server_id: The server identifier (must not contain underscores)
        tool_name: The tool name (alphanumeric only)

    Returns:
        Qualified name in format `server-id_ToolName`

    Raises:
        ValueError: If server_id or tool_name is empty
    """
    if not server_id:
        raise ValueError("server_id cannot be empty")
    if not tool_name:
        raise ValueError("tool_name cannot be empty")
    return f"{server_id}_{tool_name}"


def decode_qualified_name(qualified_name: str) -> tuple[str, str]:
    """Decode qualified name to (server_id, tool_name).

    Splits on the first underscore to extract server_id and tool_name.
    Server IDs cannot contain underscores, so the first underscore
    is always the separator.

    Args:
        qualified_name: The qualified name in format `server-id_ToolName`

    Returns:
        Tuple of (server_id, tool_name)

    Raises:
        ValueError: If qualified_name doesn't contain an underscore separator
    """
    if not qualified_name:
        raise ValueError("qualified_name cannot be empty")

    parts = qualified_name.split("_", 1)
    if len(parts) != 2:
        raise ValueError(f"Invalid qualified name format: {qualified_name}")

    server_id, tool_name = parts
    if not server_id:
        raise ValueError(f"Invalid qualified name format: {qualified_name}")
    if not tool_name:
        raise ValueError(f"Invalid qualified name format: {qualified_name}")

    return server_id, tool_name


def qualified_name_to_python_identifier(qualified_name: str) -> str:
    """Convert qualified tool name to valid Python identifier.

    Used by CEDAR and other code generators to create callable function names.
    Converts underscores and hyphens, and camelCase to snake_case.
    Prepends underscore if result would start with a digit.

    Examples:
        roots-geospatial-esri_QueryFeatures -> roots_esri_query_features
        my-server_getData -> my_server_get_data
        0_tool -> _0_tool

    Args:
        qualified_name: The qualified name to convert

    Returns:
        A valid Python identifier in snake_case

    Raises:
        ValueError: If qualified_name is empty
    """
    if not qualified_name:
        raise ValueError("qualified_name cannot be empty")

    name = qualified_name.replace("-", "_")

    # Convert camelCase to snake_case
    result = []
    for i, char in enumerate(name):
        if char.isupper() and i > 0 and name[i - 1] != "_":
            result.append("_")
        result.append(char.lower())

    identifier = "".join(result)

    if identifier and identifier[0].isdigit():
        identifier = "_" + identifier

    return identifier

"""Utility modules for Fangorn core.

This package contains pure utilities with minimal dependencies:
- naming: Tool naming contract for MCP-compliant tool identification
- context: Request context model for call chain propagation
- constants: HTTP header constants for workspace propagation
- encoder: JSON encoder for numpy/pandas types
- bearer: Bearer-token extraction from an Authorization header
- workspace_layout: The S3 key layouts a workspace's data may live under
"""

from .bearer import extract_bearer_token
from .constants import (
    HEADER_EXECUTION_ID,
    HEADER_WORKSPACE_ID,
)
from .context import PlatformRole, PrincipalType, RequestContext
from .naming import (
    decode_qualified_name,
    encode_qualified_name,
    qualified_name_to_python_identifier,
    validate_server_id,
    validate_tool_name,
)
from .workspace_layout import (
    DEFAULT_DATA_PREFIX,
    ICEBERG_WAREHOUSE_PREFIX,
    WORKSPACE_ID_PATTERN,
    is_in_workspace_layouts,
    is_under_prefix,
    require_in_workspace_layouts,
    workspace_data_prefix,
    workspace_layout_prefixes,
    workspace_namespace,
)

__all__ = [
    # Constants
    "HEADER_EXECUTION_ID",
    "HEADER_WORKSPACE_ID",
    # Context
    "PrincipalType",
    "PlatformRole",
    "RequestContext",
    # Encoder
    "SafeEncoder",
    # Bearer
    "extract_bearer_token",
    # Naming
    "decode_qualified_name",
    "encode_qualified_name",
    "qualified_name_to_python_identifier",
    "validate_server_id",
    "validate_tool_name",
    # Workspace layout
    "DEFAULT_DATA_PREFIX",
    "ICEBERG_WAREHOUSE_PREFIX",
    "WORKSPACE_ID_PATTERN",
    "is_in_workspace_layouts",
    "is_under_prefix",
    "require_in_workspace_layouts",
    "workspace_data_prefix",
    "workspace_layout_prefixes",
    "workspace_namespace",
]


def __getattr__(name: str):
    if name == "SafeEncoder":
        from .encoder import SafeEncoder

        return SafeEncoder
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

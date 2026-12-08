"""MCP server infrastructure for Fangorn platform.

This module provides base classes and utilities for building MCP servers:
- FangornMCP: High-level FastMCP wrapper with configuration support
- FangornMCPServer: Low-level server with middleware support
- MCPServerSettings: Configuration model for MCP servers
- run_server: uvicorn entry point forwarding the settings' bind and timeouts
- ContentLabels: Labels for MCP content types
- Middleware utilities for request/notification processing
- tool_handler: Decorator that wraps @app.tool with auth + logging + error
  translation so handler bodies contain only business logic
- raise_tool_error: Helper that raises McpError with a structured ErrorCode

Authentication Flow:
    1. MCPHttpAuthMiddleware validates JWT via Warden at HTTP layer
    2. create_warden_middleware bridges context to MCP tool handlers
    3. Tool handlers use require_request_context() to get authenticated context
"""

from fangorn.heartwood.enums.content_labels import ContentLabels

from .context import BaseToolContext
from .errors import raise_tool_error
from .http_auth_middleware import (
    AuthorizationError,
    MCPHttpAuthMiddleware,
    RequestContextResolver,
    create_warden_resolver,
    get_request_context,
    set_request_context,
)
from .map_layer_styles import (
    COLORED_MAP_LAYER_STYLES,
    LAYER_ACTION_PARAMETERS,
    LAYER_APPEARANCE_PARAMETERS,
    MAP_LAYER_NAMED_COLORS,
    MAP_LAYER_STYLES,
    MAP_LAYER_WIDTH_RANGE,
    SET_LAYER_STYLE_PARAMETERS,
    WEIGHTED_MAP_LAYER_STYLES,
    color_field_rejection,
    label_field_rejection,
    layer_action_rejection,
    layer_style_rejection,
    normalize_layer_color,
)
from .middleware import (
    MCPMiddlewareStack,
    MiddlewareTypes,
    contextual_logging,
)
from .models import MCPServerSettings
from .responses import text_response
from .runner import run_server
from .server import (
    FangornMCP,
    FangornMCPServer,
    WardenClientProtocol,
    get_client_identity,
    get_logging_context,
    get_workspace_id,
    read_client_ctx,
)
from .tls import verify_tls_material
from .tool import ContextBuilder, ToolContext, create_tool_scope
from .ui_action_report import (
    ACCEPTED_ACTION_PATTERN,
    accepted_action_line,
    rejected_action_line,
)
from .warden_middleware import (
    create_warden_middleware,
    get_mcp_request_context,
    require_request_context,
    set_mcp_request_context,
)
from .worker_context import (
    WorkerContext,
    WorkerContextError,
    get_worker_context,
    report_progress,
)

__all__ = [
    # Server classes
    "FangornMCP",
    "FangornMCPServer",
    # Protocols
    "WardenClientProtocol",
    "ToolContext",
    # Configuration
    "MCPServerSettings",
    "ContentLabels",
    # Process entry point
    "run_server",
    # UIAction report wire format (shared by Xylem's tool and Entmoot's parser)
    "ACCEPTED_ACTION_PATTERN",
    "accepted_action_line",
    "rejected_action_line",
    # Map layer styles the UI renders (shared by Xylem's tool and Entmoot's SDK)
    "COLORED_MAP_LAYER_STYLES",
    "LAYER_ACTION_PARAMETERS",
    "LAYER_APPEARANCE_PARAMETERS",
    "MAP_LAYER_NAMED_COLORS",
    "MAP_LAYER_STYLES",
    "MAP_LAYER_WIDTH_RANGE",
    "SET_LAYER_STYLE_PARAMETERS",
    "WEIGHTED_MAP_LAYER_STYLES",
    "color_field_rejection",
    "label_field_rejection",
    "layer_action_rejection",
    "layer_style_rejection",
    "normalize_layer_color",
    # MCP middleware (request/notification level)
    "MCPMiddlewareStack",
    "MiddlewareTypes",
    "contextual_logging",
    "create_warden_middleware",
    # HTTP middleware (Starlette level)
    "MCPHttpAuthMiddleware",
    "RequestContextResolver",
    "AuthorizationError",
    "create_warden_resolver",
    # Context access (HTTP layer)
    "get_request_context",
    "set_request_context",
    # Context access (MCP layer)
    "get_mcp_request_context",
    "set_mcp_request_context",
    "require_request_context",
    # Helper functions
    "read_client_ctx",
    "get_logging_context",
    "get_client_identity",
    "get_workspace_id",
    # Worker context
    "WorkerContext",
    "WorkerContextError",
    "get_worker_context",
    "report_progress",
    # Tool scope scaffolding
    "BaseToolContext",
    "raise_tool_error",
    "text_response",
    "create_tool_scope",
    "ContextBuilder",
    "verify_tls_material",
]

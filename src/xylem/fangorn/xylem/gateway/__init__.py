"""MCP Gateway - Centralized coordination service for MCP servers.

This module provides the gateway's own functionality:
- Search: Tool discovery across registered servers
- Service: Gateway orchestration (from domain layer)
- Registry: Server registration (from infrastructure layer)

For models (ToolDefinition, ServerRegistration, etc.), import from fangorn.heartwood.models.
For exceptions, import from fangorn.xylem.domain.exceptions.
"""

from fangorn.xylem.domain.interfaces import ServerRegistry
from fangorn.xylem.domain.services import GatewayService
from fangorn.xylem.gateway.search import (
    AllToolsSearcher,
    PatternMatchSearcher,
    ToolSearcher,
    create_searcher,
)
from fangorn.xylem.infrastructure.mcp import MCPConnector
from fangorn.xylem.infrastructure.persistence import PostgresServerRegistry

__all__ = [
    # Service (from domain)
    "GatewayService",
    # Registry interface and implementation
    "PostgresServerRegistry",
    "ServerRegistry",
    # Connector (from infrastructure)
    "MCPConnector",
    # Search
    "AllToolsSearcher",
    "PatternMatchSearcher",
    "ToolSearcher",
    "create_searcher",
]

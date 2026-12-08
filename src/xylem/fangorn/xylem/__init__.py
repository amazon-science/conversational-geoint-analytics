"""Xylem - Data transport layer for the Fangorn platform.

This package provides dataset management, analytics, and query capabilities
through both REST and MCP interfaces.

DDD Architecture (enforced by import-linter; see pyproject.toml):
    - domain/: Pure business logic (models, interfaces/ports, services)
    - application/: Use-case orchestration (use_cases)
    - infrastructure/: External integrations implementing domain ports
    - api/: Interface + composition layer (rest, mcp, resources)

Usage:
    from fangorn.xylem.api.resources import XylemResources
    from fangorn.xylem.domain.models import WorkspaceObjectMeta
    from fangorn.xylem.domain.services import ObjectCatalogueService, GatewayService
"""

__all__: list[str] = []

"""Workspace management for Warden.

This module provides workspace storage and ID generation for the Fangorn platform.
Warden is the authority for workspace IDs, ensuring uniqueness and consistent format.
"""

from fangorn.warden.workspace.generator import generate_workspace_id
from fangorn.warden.workspace.store import PostgresWorkspaceStore

__all__ = [
    "generate_workspace_id",
    "PostgresWorkspaceStore",
]

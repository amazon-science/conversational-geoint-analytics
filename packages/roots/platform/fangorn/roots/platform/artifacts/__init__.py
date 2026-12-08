"""Roots Artifacts - Document artifact MCP server.

This package provides an MCP server for creating, reading, updating,
and deleting document artifacts (markdown, code, HTML, SVG) as
first-class DOCUMENT workspace objects.

Tools:
    - SaveArtifact: Persist an agent-authored document (validate + store; no
      generation). Invalid content is rejected here — there is no separate
      validation verb.
    - UpdateArtifact: Update an existing artifact's content
    - GetArtifact: Read artifact content by ID
    - ListArtifacts: List artifacts in the current workspace
    - DeleteArtifact: Remove an artifact

Usage:
    To run the server:
        roots-platform-artifacts

    Or import programmatically:
        from fangorn.roots.platform.artifacts.app import app
        from fangorn.roots.platform.artifacts.server import main
"""

from fangorn.roots.platform.artifacts.config import ArtifactServerConfig

__all__ = ["ArtifactServerConfig"]

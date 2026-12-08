"""Entmoot infrastructure layer.

Implements domain interfaces with concrete technologies:
- clients/: HTTP clients for external services (Xylem, Warden, Bedrock)
- persistence/: Data persistence (PostgreSQL agent store)
- sandbox/: Sandboxed Python execution and the CEDAR SDK
- observability/: Tracing and metrics hooks
"""

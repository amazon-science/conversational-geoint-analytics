"""Audit log module for authorization decision recording."""

import uuid

__all__ = ["generate_audit_id"]


def generate_audit_id() -> str:
    """Generate a unique audit event ID."""
    return f"audit-{uuid.uuid4().hex[:12]}"

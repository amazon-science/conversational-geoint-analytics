"""Resource permission management for Warden.

This module provides storage and evaluation of fine-grained resource permissions.
"""

import uuid


def generate_permission_id() -> str:
    """Generate a unique permission ID.

    Returns:
        A unique permission ID in format 'perm-{uuid12}'.
    """
    return f"perm-{uuid.uuid4().hex[:12]}"

"""Workspace ID generation for Warden.

Warden is the authority for workspace IDs. All workspace IDs are generated
by Warden to ensure uniqueness and consistent format.
"""

import uuid


def generate_workspace_id() -> str:
    """Generate a unique workspace ID.

    Returns:
        A unique workspace ID in format 'ws-{uuid}' where uuid is
        the first 12 characters of a UUID4 hex string.

    Example:
        >>> workspace_id = generate_workspace_id()
        >>> workspace_id.startswith("ws-")
        True
        >>> len(workspace_id)
        15
    """
    return f"ws-{uuid.uuid4().hex[:12]}"

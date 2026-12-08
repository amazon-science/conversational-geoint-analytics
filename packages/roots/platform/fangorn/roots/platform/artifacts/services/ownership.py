"""Decide whether a catalogue record is an artifact this server may act on.

Xylem's ``GET /api/v1/datasets/{id}`` resolves across every workspace the
caller can read and needs only a read grant, so the record it returns may be
any dataset — a Parquet table, another server's document, or a record in a
different workspace. The artifact tools act with the pod's own S3 credentials,
so they must refuse anything that is not one of their own artifacts first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fangorn.roots.core.storage import DocumentStorage


def is_workspace_artifact(
    meta: dict[str, Any], workspace_id: str, storage: DocumentStorage
) -> bool:
    """Whether ``meta`` is an artifact this server wrote in ``workspace_id``.

    Args:
        meta: Dataset metadata as returned by Xylem's dataset GET.
        workspace_id: The caller's current workspace.
        storage: The artifacts server's document storage (owns the prefix and
            source name artifacts are written under).

    Returns:
        True only for a record in ``workspace_id`` whose provenance source is
        this server and whose location, if any, sits under the workspace's
        artifact prefix. ``structure`` is not checked: Xylem reports records
        written before it existed as ``structured``, and the prefix check
        already confines the bytes to this server's own artifacts.
    """
    provenance = meta.get("provenance") or {}
    location = meta.get("location")
    return (
        meta.get("workspace_id") == workspace_id
        and provenance.get("source") == storage.source_name
        and (not location or storage.is_workspace_location(location, workspace_id))
    )

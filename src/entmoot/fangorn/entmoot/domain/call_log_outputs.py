"""The datasets a run produced, read from its SDK call log.

An agent persists datasets by calling SDK tools through the invoker, and every
such call is logged with the ``datastore_ref`` the gateway created, so the call
log IS the output manifest. A saved-script run reports these as its outputs; a
spawned worker hands them back to its lead.

The chat executor's auto-surface net deliberately uses a looser rule (any
dataset-shaped result, ``WorkspaceObject.looks_like_object``): it only picks
something to show the user, and showing a dataset the turn read is fine there.
These helpers answer a different question — what the run MADE — so a read must
not count.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceRef

if TYPE_CHECKING:
    from fangorn.entmoot.domain.models.call_log import CallLogEntry


def output_refs_from_call_log(entries: list[CallLogEntry]) -> list[dict[str, Any]]:
    """The datasets a run produced, in creation order.

    Keyed on ``datastore_ref``, which the gateway sets only when it persisted the
    call's output. A read such as workspace.find/schema can also return a
    dataset-shaped dict with an id, but that existing object is an input, not
    something this run produced.

    Args:
        entries: The run's call log, oldest first.

    Returns:
        Ref dicts (``{"id": ...}`` plus the persisted result's fields when the
        result is a dict), de-duplicated, skipping errored calls and ``script-``
        execution artifacts.
    """
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if entry.is_error:
            continue
        ref_id = entry.datastore_ref if isinstance(entry.datastore_ref, str) else None
        if ref_id is None or ref_id.startswith("script-") or ref_id in seen:
            continue
        seen.add(ref_id)
        ref = dict(entry.result) if isinstance(entry.result, dict) else {}
        ref["id"] = ref_id
        refs.append(ref)
    return refs


def harvest_worker_datasets(
    entries: list[CallLogEntry], max_datasets: int
) -> tuple[list[WorkspaceRef], int]:
    """The datasets a worker's SDK calls persisted, as refs the lead can use.

    Read from the worker's call log, which records the server's response to each
    call. Workers are built with ``emit_events=False``, so no ToolReturn event
    exists to watch; and a worker's prose is not a source of ids, since a model
    can mistype or invent one.

    The newest ``max_datasets`` are kept: a worker's answers come after its
    intermediates. A persisted output whose receipt does not validate as a
    ``WorkspaceRef`` is logged and counted, not handed back half-described.

    Args:
        entries: The worker's call log, oldest first.
        max_datasets: Most refs to hand back.

    Returns:
        ``(refs, omitted)`` — the refs in creation order, and how many outputs
        were left out.
    """
    refs: list[WorkspaceRef] = []
    unreadable = 0
    for raw in output_refs_from_call_log(entries):
        try:
            refs.append(WorkspaceRef.model_validate(raw))
        except ValidationError:
            unreadable += 1
            logger.warning(
                "Spawn worker output is not a readable WorkspaceRef; not handed back",
                dataset_id=raw["id"],
            )
    kept = refs[-max_datasets:]
    return kept, unreadable + len(refs) - len(kept)


__all__ = ["harvest_worker_datasets", "output_refs_from_call_log"]

"""The row-cap truncation contract, stated once for every Roots tool.

A tool that bounds how many rows it returns — a WFS or ESRI query's
``max_features``, a Location or OpenSearch search's ``max_results``, a STAC
search's ``max_items``, a Socrata feed's ``limit``, an MTA or Citi Bike
snapshot's ``max_vehicles`` / ``max_stations`` — can land exactly on that bound,
and a result on its bound is a slice of a larger answer rather than the answer.
So it says so, in one wording, rather than reading as complete.

Equality with the bound is the trigger, and the bound is the one the fetch
actually ran under, not the one the caller asked for. Storage appends the
notice and marks the dataset ``truncated`` with its ``row_cap``, at both of its
write boundaries — ``persist_and_respond`` for a single-shot write and
``finalize_incremental`` for a streamed one. A tool opts
in by naming its cap, never by writing its own hedge, which is also what keeps
the notice from being appended twice.

A tool that can continue by cursor (the OGC/WFS tools) does not use this
contract: its capped result is not final, so it reports an ``IngestStatus``
line instead (``fangorn.roots.geospatial.ogc.ingest_status``) and names no ``row_cap``. Each
tool uses exactly one of the two.
"""

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import CAP_TRUNCATION_NOTICE, cap_note

__all__ = ["CAP_TRUNCATION_NOTICE", "cap_notice", "is_capped"]


def is_capped(total_rows: int, row_cap: int | None) -> bool:
    """True when a result landed on, or past, the cap it was fetched under.

    Args:
        total_rows: Rows the call actually returned.
        row_cap: The cap the call was bounded by, or None if it had none.

    Returns:
        Whether the result is a slice of a larger answer.
    """
    return bool(row_cap) and total_rows >= row_cap


def cap_notice(
    total_rows: int,
    row_cap: int | None,
    *,
    workspace_id: str,
    dataset_id: str,
) -> str:
    """Say so when a result landed exactly on the producer's row ceiling.

    Equality with the cap is the only signal available at this layer — a
    server's own "more rows exist" flag is consumed inside the pager — so at
    worst a source holding exactly ``row_cap`` rows gets a hedge it did not
    need, which is the safe direction to be wrong in.

    The warning binds the workspace and dataset, so a grep for cap hits
    attributes them rather than yielding a bare count, which is what deciding
    whether a deployment's cap is too low needs.

    Args:
        total_rows: Rows the call actually returned.
        row_cap: The cap the call was bounded by, or None if it had none.
        workspace_id: Workspace the result was written to.
        dataset_id: Dataset the result was written as.

    Returns:
        A sentence to append to the tool's summary, or ``""`` when the result
        came in under an existing cap or the call declared no cap at all.
    """
    if not is_capped(total_rows, row_cap):
        return ""
    logger.warning(
        "Query result truncated at the per-query row cap",
        row_cap=row_cap,
        rows=total_rows,
        workspace_id=workspace_id,
        dataset_id=dataset_id,
    )
    return (
        f". {cap_note(row_cap)} Re-running the same call returns the same first page."
    )

"""Dimension propagation helpers for transformer tools.

Transforms that change row cardinality (fan-out joins, dissolves) must not
carry their input's tabular axis forward: the identity column may survive
in the output *schema* while no longer being unique per row, and
``TabularInfo.surviving_identity()`` at the persist boundary judges
survival by column presence alone.  Such tools declare the loss here, at
the tool layer, by stripping the tabular axis from the base dimensions
they pass to storage.  All other axes (spatial, temporal, ...) still
propagate through their own ``propagate()`` checks.
"""

from __future__ import annotations

from fangorn.heartwood.models import Dimensions


def without_tabular(dims: Dimensions | None) -> Dimensions | None:
    """Return a copy of ``dims`` with the tabular axis removed.

    For transforms that do not preserve one-output-row-per-input-row
    (spatial joins, grouped dissolves, pairwise distance): the input's
    identity column is no longer a per-row identity even when the column
    itself survives, so the tabular claim must not propagate.

    Args:
        dims: The input dataset's dimensions, or None.

    Returns:
        A copy without the tabular axis, or None when ``dims`` is None.
    """
    if dims is None:
        return None
    return dims.model_copy(update={"tabular": None})


__all__ = ["without_tabular"]

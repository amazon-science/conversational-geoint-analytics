"""Flat request fields → dimension mapping.

Register endpoints keep flat ``columns`` / ``identity_column`` and
``latitude_column`` / ``longitude_column`` / ``extent`` request fields for
external registrars (Flink jobs, registration scripts) while the stored shape
is ``dimensions``. This is the single mapping the routes share.
"""

from __future__ import annotations

from fastapi import HTTPException, status

from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo, TabularInfo


def merge_flat_tabular(
    dimensions: Dimensions | None,
    columns: list[dict[str, str]] | None,
    identity_column: str | None,
) -> Dimensions | None:
    """Fold flat request fields into ``dimensions.tabular``.

    A tabular dimension is whole or absent: the flat fields must be sent
    together — a partial declaration is a 422, never a half-formed axis.
    A caller-supplied ``dimensions.tabular`` is authoritative — the flat
    fields never clobber it. When neither flat field is set, the input
    passes through untouched.

    Args:
        dimensions: Dimensions from the request body, if any.
        columns: Flat column schema from the request body.
        identity_column: Flat identity declaration from the request body.

    Returns:
        Dimensions carrying a tabular axis when one was declared either
        way, or the input (possibly None) when nothing tabular was sent.

    Raises:
        HTTPException: 422 when exactly one flat field is provided, or
            when the declared identity is not in the declared columns.
    """
    if columns is None and identity_column is None:
        return dimensions
    if columns is None or identity_column is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "columns and identity_column declare the tabular dimension "
                "together — send both or neither"
            ),
        )
    if dimensions is not None and dimensions.tabular is not None:
        return dimensions
    merged = dimensions or Dimensions()
    try:
        merged.tabular = TabularInfo(columns=columns, identity_column=identity_column)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(e),
        )
    return merged


def registration_dimensions(
    dimensions: Dimensions | None,
    *,
    extent: list[float] | None,
    latitude_column: str | None,
    longitude_column: str | None,
    columns: list[dict[str, str]] | None,
    identity_column: str | None,
) -> Dimensions | None:
    """The dimensions a register request declares, flat fields folded in.

    Flat ``latitude_column`` / ``longitude_column`` / ``extent`` become the
    spatial axis when ``dimensions`` is absent, and flat ``columns`` /
    ``identity_column`` the tabular axis (see :func:`merge_flat_tabular`).

    Raises:
        HTTPException: 422 when the flat tabular fields are partial.
    """
    if dimensions is None and (extent or latitude_column or longitude_column):
        dimensions = Dimensions(
            spatial=SpatialInfo(
                extent=extent,
                latitude_column=latitude_column,
                longitude_column=longitude_column,
            ),
        )
    return merge_flat_tabular(dimensions, columns, identity_column)

"""Column vocabulary shared across subpackages and by downstream packages.

The package's public contract for naming and resolving the columns of an
observation frame: :class:`TrackSchema` bundles the six column roles nearly
every ``fangorn.roots.geospatial.science`` function needs, :func:`resolve_col` and
:func:`resolve_cols` map requested names onto a DataFrame's actual ones, and
:func:`parse_timestamps` parses a timestamp column.

Resolution is a *case* bridge only — it never matches semantically
(``LAT`` will not find ``latitude``). That is a deliberate design position,
documented on :func:`resolve_col`, and downstream callers depend on it: guessing
a column's meaning from its name is how an analysis silently runs on the wrong
data. Treat it as public API and change it accordingly.

**There is one way to tell a function which columns to use: pass the ``*_col``
strings.** Public functions take ``lat_col``, ``time_col``, and so on; the caller
states the mapping, because no naming convention fits arbitrary observation data.
Three functions used to *also* accept a ``schema=TrackSchema(...)`` object as a
second, differently-implemented route to the same thing — one honoured all six
roles, the other two honoured a subset of a six-field object. That
parameter is gone; nothing outside the package's own tests ever passed it.

:class:`TrackSchema` remains as the record of the package's **default** column
names, which a ``*_col`` of ``None`` falls back to. It is not a parameter of any
public function. Those defaults are a convenience for OMTAD-shaped frames and
never a guess to rely on: a wrong one raises :class:`KeyError` naming the role
and listing the columns that are present, so the fix is one call away.
"""

from __future__ import annotations

import pandas as pd
from pydantic import BaseModel, ConfigDict

__all__ = [
    "TrackSchema",
    "parse_timestamps",
    "resolve_col",
    "resolve_cols",
]


class TrackSchema(BaseModel):
    """Column name mapping for track/observation DataFrames.

    Bundles the column names that nearly every fangorn.roots.geospatial.science function needs,
    eliminating repetitive ``entity_id_col, time_col, lat_col, ...`` parameter
    lists. Use ``resolve(df)`` to validate all columns against a DataFrame
    and get back a resolved copy with exact column names.

    The defaults are OMTAD's column names (``CRAFT_ID``/``LAT``/``LON``/…), not
    AIS's — AIS-standard data uses ``mmsi``/``sog``/``cog``, which these
    defaults do NOT match. Treat them as a convenience for OMTAD-shaped frames
    only, and set every field explicitly for anything else. ``resolve`` matches
    case-insensitively (``LAT`` finds ``lat``) but never semantically
    (``LAT`` will not find ``latitude``).

    Example::

        schema = TrackSchema(entity_id="MMSI", bearing="COG")
        resolved = schema.resolve(df)
        df.groupby(resolved.entity_id)
    """

    model_config = ConfigDict(frozen=True)

    entity_id: str = "CRAFT_ID"
    time: str = "TIMESTAMP"
    lat: str = "LAT"
    lon: str = "LON"
    speed: str = "SPEED"
    bearing: str = "COURSE"

    def resolve(
        self, df: pd.DataFrame, *, required_fields: set[str] | None = None
    ) -> TrackSchema:
        """Resolve all column names against a DataFrame with case-insensitive fallback.

        Args:
            df: DataFrame to resolve against.
            required_fields: Which schema fields must be present. Defaults to
                {"entity_id", "time", "lat", "lon"}. Pass an empty set to make
                all fields optional.

        Returns:
            New TrackSchema with resolved (actual) column names from df.

        Raises:
            KeyError: If a required field's column is not found in df.
        """
        if required_fields is None:
            required_fields = {"entity_id", "time", "lat", "lon"}

        fields = ("entity_id", "time", "lat", "lon", "speed", "bearing")
        resolved = resolve_cols(
            df,
            {field: getattr(self, field) for field in fields},
            optional={field for field in fields if field not in required_fields},
        )
        return self.model_copy(update=resolved)


def resolve_col(df: pd.DataFrame, name: str, *, required: bool = True) -> str:
    """Resolve a column name with case-insensitive fallback.

    Handles column case differences that arise from data sources normalizing
    column names (e.g., Iceberg lowercases, CSVs may uppercase). This is a
    *case* bridge only — it deliberately does NOT map semantic aliases
    (``LAT`` ≠ ``latitude``), because guessing a column's meaning from its name
    is exactly the kind of hidden magic that silently analyzes the wrong data.

    When the column is absent, the behavior depends on ``required``:

    * ``required=True`` (default): raise a descriptive ``KeyError`` naming the
      column, listing the columns that ARE present, and pointing at the
      ``*_col`` override. This turns the old cryptic ``KeyError: 'latitude'``
      (raised later at ``df[col]`` access) into an actionable message the
      caller — or an agent — can fix in one step by passing the real column
      name. Callers that always consume the resolved column should use this.
    * ``required=False``: return ``name`` unchanged. For sites that resolve a
      column up front but only use it on some code paths (so a legitimately
      absent column must not raise until it is actually accessed).

    Args:
        df: DataFrame whose columns to resolve against.
        name: Requested column name (any case).
        required: Whether an absent column raises (True) or is returned
            unchanged (False).

    Returns:
        The actual column name in ``df`` (matched exactly or case-insensitively),
        or ``name`` unchanged when absent and ``required=False``.

    Raises:
        KeyError: If the column is absent and ``required`` is True.
    """
    if name in df.columns:
        return name
    lower = name.lower()
    for col in df.columns:
        if col.lower() == lower:
            return col
    if required:
        available = ", ".join(map(str, df.columns))
        raise KeyError(
            f"Column '{name}' not found. Available columns: [{available}]. "
            f"Pass the matching *_col parameter (e.g. the lat_col/lon_col/"
            f"time_col/entity_id_col argument) with the actual column name."
        )
    return name


def resolve_cols(
    df: pd.DataFrame,
    requested: dict[str, str],
    *,
    optional: set[str] | None = None,
) -> dict[str, str]:
    """Resolve several column roles at once, reporting *all* failures together.

    ``resolve_col`` raises on the first column it cannot find, so a caller
    resolving six roles needs up to six attempts to learn six names. That
    serial cost is a real problem for an agent caller: each failure is a round
    trip, and the cheapest-looking escape is to rewrite the data to match the
    parameter names instead of passing them. Reporting every unresolved role in
    one error makes a single correction sufficient.

    Resolution semantics per role are unchanged — exact match, then
    case-insensitive — so this only affects how failures are *reported*.

    Args:
        df: DataFrame whose columns to resolve against.
        requested: Map of parameter name (e.g. ``"lat_col"``) to the requested
            column name. Parameter names are used in the error so the caller
            knows which argument to correct.
        optional: Parameter names that may be absent. These are returned
            unchanged when missing rather than reported, matching
            ``resolve_col(..., required=False)``.

    Returns:
        Map of the same parameter names to resolved (actual) column names.

    Raises:
        KeyError: If any required role is unresolved. The message names every
            unresolved parameter with the column it asked for, and lists the
            columns that ARE present.
    """
    optional = optional or set()
    resolved: dict[str, str] = {}
    unresolved: list[tuple[str, str]] = []

    for param, name in requested.items():
        try:
            resolved[param] = resolve_col(df, name, required=param not in optional)
        except KeyError:
            unresolved.append((param, name))

    if unresolved:
        available = ", ".join(map(str, df.columns))
        detail = "; ".join(f"{param}='{name}'" for param, name in unresolved)
        raise KeyError(
            f"{len(unresolved)} column role(s) could not be resolved: {detail}. "
            f"Available columns: [{available}]. Inspect the dataset schema and "
            f"pass the actual column name for each role listed above — do not "
            f"rename or rewrite the data to match these parameter names."
        )
    return resolved


def parse_timestamps(values: pd.Series) -> pd.Series:
    """Parse a column of timestamp strings into pandas datetimes, precision-safe.

    Real observation data (AIS pings, SQL-derived tables) mixes fractional-second
    precision within a single column — e.g. ``...T00:00:00.999999999`` next to a
    bare ``...T01:30:00``. A plain ``pd.to_datetime`` infers the format from the
    first element only, locks onto ``%...%S.%f``, then raises ``ValueError`` on
    the first row that lacks a fractional part. Passing ``format="ISO8601"`` lets
    pandas parse each ISO-8601 string on its own terms, tolerating the mix.

    Only object/string columns get the ``ISO8601`` hint. Already-datetime
    columns and numeric epoch values are passed through to a plain
    ``to_datetime`` so their existing (non-ISO) parsing is preserved — the
    ISO8601 format string only understands strings.

    Args:
        values: Series of timestamp values (ISO-8601 strings, datetimes, etc.).

    Returns:
        Series of parsed ``datetime64`` values.
    """
    if values.dtype == object or pd.api.types.is_string_dtype(values):
        return pd.to_datetime(values, format="ISO8601")
    return pd.to_datetime(values)

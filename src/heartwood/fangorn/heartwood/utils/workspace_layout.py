"""Where a workspace's data may live in the data bucket.

One definition of the three key layouts every workspace read is bounded by:

- ``{data_prefix}/{workspace_id}/…`` — Xylem uploads and every roots server's
  Parquet/BLOB output (``data_prefix`` is ``XYLEM_S3_PREFIX``, ``xylem``).
- ``xylem/iceberg/{workspace_ns}/…`` — Iceberg tables, one namespace per
  workspace (``workspace_ns`` is the id with ``-`` → ``_``).
- ``{workspace_id}/…`` at the bucket root — datasets registered by
  ``register-datasets.sh`` and the demo feeds.

The containment check works on the raw string, because that is what DuckDB
secret scopes and ``allowed_directories`` match on: a key is refused if it has
an empty, ``.`` or ``..`` segment, or a percent-encoded dot, slash or
backslash, so it cannot appear to sit inside a prefix it escapes once a lower
layer normalises it. Every prefix ends in ``/`` and is literal, so a glob in
the remainder can only widen the match inside the workspace.
"""

from __future__ import annotations

import re

__all__ = [
    "DEFAULT_DATA_PREFIX",
    "ICEBERG_WAREHOUSE_PREFIX",
    "WORKSPACE_ID_PATTERN",
    "is_in_workspace_layouts",
    "is_under_prefix",
    "require_in_workspace_layouts",
    "workspace_data_prefix",
    "workspace_layout_prefixes",
    "workspace_namespace",
]

DEFAULT_DATA_PREFIX = "xylem"
"""Key prefix Xylem and the roots servers write workspace data under."""

ICEBERG_WAREHOUSE_PREFIX = "xylem/iceberg"
"""Key prefix of the Iceberg warehouse inside the data bucket."""

WORKSPACE_ID_PATTERN = re.compile(r"ws-[a-zA-Z0-9-]+")
"""Workspace id format (match with ``fullmatch``).

Warden issues ``ws-<12 hex>``; demo and test workspaces use other
alphanumeric-with-hyphens suffixes. Nothing outside this set can carry a
separator or glob into the prefix it names, and the ``ws-`` lead means an id
can never be a shared prefix such as ``xylem``.
"""

_SCHEME = "s3://"

# A bucket name: no separator, no glob, no scheme.
_BUCKET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Percent-encoded ``.``, ``/`` and ``\``: decoded by some HTTP layers, so
# ``%2e%2e`` would turn into a ``..`` segment after the check passed.
_ENCODED_SEPARATOR = re.compile(r"%(2e|2f|5c)", re.IGNORECASE)


def workspace_namespace(workspace_id: str) -> str:
    """Iceberg namespace for a workspace (``-`` → ``_``)."""
    return workspace_id.replace("-", "_")


def workspace_data_prefix(
    workspace_id: str,
    *,
    bucket: str,
    data_prefix: str = DEFAULT_DATA_PREFIX,
) -> str:
    """The ``{data_prefix}/{workspace_id}/`` layout alone, as an ``s3://`` prefix.

    For checks bounded to the layout Xylem and roots write datasets under (a
    predictor's request data, a server's own artifacts) rather than all three.

    Args:
        workspace_id: The workspace whose data prefix to build.
        bucket: The data bucket.
        data_prefix: Prefix Xylem and roots write datasets under.

    Returns:
        The prefix, ending in ``/``.

    Raises:
        ValueError: If the bucket or workspace id is malformed.
    """
    if not bucket or not _BUCKET.fullmatch(bucket):
        raise ValueError("No valid data bucket is configured")
    if not workspace_id or not WORKSPACE_ID_PATTERN.fullmatch(workspace_id):
        raise ValueError("Invalid workspace id")
    root = f"{_SCHEME}{bucket}/"
    data = data_prefix.strip("/")
    return f"{root}{data}/{workspace_id}/" if data else f"{root}{workspace_id}/"


def workspace_layout_prefixes(
    workspace_id: str,
    *,
    bucket: str,
    data_prefix: str = DEFAULT_DATA_PREFIX,
) -> tuple[str, ...]:
    """The ``s3://`` prefixes a workspace's data may live under.

    Args:
        workspace_id: The workspace whose layouts to build.
        bucket: The data bucket.
        data_prefix: Prefix Xylem and roots write datasets under.

    Returns:
        The distinct prefixes, each ending in ``/``.

    Raises:
        ValueError: If the bucket or workspace id is malformed.
    """
    data = workspace_data_prefix(workspace_id, bucket=bucket, data_prefix=data_prefix)
    root = f"{_SCHEME}{bucket}/"
    return tuple(
        dict.fromkeys((
            data,
            f"{root}{ICEBERG_WAREHOUSE_PREFIX}/{workspace_namespace(workspace_id)}/",
            f"{root}{workspace_id}/",
        ))
    )


def _require_canonical(location: str) -> str:
    """Refuse a location whose key could normalise into another prefix.

    Returns:
        The location's bucket.

    Raises:
        ValueError: If the location is not a canonical ``s3://bucket/key``.
    """
    if not location:
        raise ValueError("Location cannot be empty")
    if not location.startswith(_SCHEME):
        raise ValueError("Location must be an S3 URI (s3://bucket/key)")

    location_bucket, _, key = location[len(_SCHEME) :].partition("/")
    if not location_bucket or not key:
        raise ValueError("Location must include both bucket and key")

    # A trailing ``/`` names a directory (an Iceberg table root); any other
    # empty segment is a ``//``.
    segments = key.removesuffix("/").split("/")
    if "" in segments:
        raise ValueError("Empty path segments (//) are not allowed")
    if "." in segments or ".." in segments:
        raise ValueError("Path traversal patterns (..) are not allowed")
    if "\\" in key or _ENCODED_SEPARATOR.search(key):
        raise ValueError("Encoded or backslash path separators are not allowed")
    return location_bucket


def is_under_prefix(location: str, prefix: str) -> bool:
    """Whether ``location`` is canonical and strictly inside one ``s3://`` prefix.

    The single-prefix form of :func:`require_in_workspace_layouts`, with the
    same canonical-key rules, for checks narrower than a workspace's layouts.

    Args:
        location: The URI to test (a trailing ``/`` names a directory).
        prefix: The boundary, an ``s3://`` prefix with or without a trailing
            slash. Anything else is never a boundary and admits nothing.
    """
    base = prefix.rstrip("/") + "/"
    if not base.startswith(_SCHEME) or not base[len(_SCHEME) :].strip("/"):
        return False
    if not location.startswith(base) or len(location) == len(base):
        return False
    try:
        _require_canonical(location)
    except ValueError:
        return False
    return True


def require_in_workspace_layouts(
    location: str,
    *,
    workspace_id: str,
    bucket: str,
    data_prefix: str = DEFAULT_DATA_PREFIX,
) -> None:
    """Refuse a location that is not strictly inside a workspace's layouts.

    Messages name the rule broken, never another workspace's path, so they are
    safe to return to the caller.

    Args:
        location: The ``s3://bucket/key`` URI to check (may contain globs).
        workspace_id: The workspace the location must belong to.
        bucket: The data bucket.
        data_prefix: Prefix Xylem and roots write datasets under.

    Raises:
        ValueError: If the location is outside the layouts or not canonical.
    """
    prefixes = workspace_layout_prefixes(
        workspace_id, bucket=bucket, data_prefix=data_prefix
    )
    if _require_canonical(location) != bucket:
        raise ValueError("Location must reference the workspace storage bucket")

    for prefix in prefixes:
        if location.startswith(prefix) and len(location) > len(prefix):
            return
    raise ValueError("Location must be within the caller's workspace namespace")


def is_in_workspace_layouts(
    location: str,
    *,
    workspace_id: str,
    bucket: str,
    data_prefix: str = DEFAULT_DATA_PREFIX,
) -> bool:
    """Non-raising form of :func:`require_in_workspace_layouts`."""
    try:
        require_in_workspace_layouts(
            location,
            workspace_id=workspace_id,
            bucket=bucket,
            data_prefix=data_prefix,
        )
    except ValueError:
        return False
    return True

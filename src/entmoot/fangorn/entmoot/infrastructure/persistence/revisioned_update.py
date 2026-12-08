"""Compare-and-swap update for tables versioned by a ``revision`` column.

Revisions come from one sequence (``NEXT_REVISION``), so a key's revision never
repeats, even across a delete and re-create.
"""

from __future__ import annotations

from collections.abc import Mapping

import asyncpg

from fangorn.entmoot.domain.revisions import RevisionConflictError

NEXT_REVISION = "nextval('agent_context_revisions')"


async def update_at_revision(
    conn: asyncpg.Connection,
    *,
    table: str,
    key: Mapping[str, object],
    fields: dict[str, object],
    allowed: frozenset[str],
    expected_revision: int,
    updated_by: str | None,
) -> asyncpg.Record | None:
    """Apply ``fields`` and take a new revision, iff it still equals the expected one.

    ``table`` and the ``key`` column names are trusted identifiers from the
    calling store; ``key`` maps each key column to its value (one column, or
    several for a composite key such as ``(workspace_id, name)``). ``fields``
    keys are checked against ``allowed`` before they reach the SQL.

    Returns:
        The updated row, or ``None`` if no row matches ``key``.

    Raises:
        ValueError: If ``fields`` names a column outside ``allowed``.
        RevisionConflictError: If the stored revision moved on.
    """
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Not updatable {table} fields: {sorted(unknown)}")
    key_columns = list(key)
    where = " AND ".join(
        f"{column} = ${index}" for index, column in enumerate(key_columns, start=1)
    )
    first = len(key_columns) + 1  # expected_revision, updated_by, then fields
    columns = sorted(fields)
    assignments = "".join(
        f"{column} = ${index}, "
        for index, column in enumerate(columns, start=first + 2)
    )
    row = await conn.fetchrow(
        f"""UPDATE {table}
            SET {assignments}revision = {NEXT_REVISION},
                updated_by = ${first + 1}, updated_at = NOW()
            WHERE {where} AND revision = ${first}
            RETURNING *""",  # nosec B608 - identifiers are trusted, columns allowlisted
        *key.values(),
        expected_revision,
        updated_by,
        *(fields[column] for column in columns),
    )
    if row is not None:
        return row
    current = await conn.fetchval(
        f"SELECT revision FROM {table} WHERE {where}",  # nosec B608 - trusted identifiers; key values bound
        *key.values(),
    )
    if current is None:
        return None
    raise RevisionConflictError(expected=expected_revision, actual=current)


__all__ = ["NEXT_REVISION", "update_at_revision"]

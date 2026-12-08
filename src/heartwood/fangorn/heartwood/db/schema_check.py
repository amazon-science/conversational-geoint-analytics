"""Startup assertion that a store's dbmate-managed tables exist.

dbmate migrations are the only owner of the database schema: a store never
creates its own tables. It checks, once in ``initialize()``, that the tables it
relies on are there, and fails startup with :class:`SchemaNotMigratedError` when
they are not — rather than self-creating them and drifting from the migration
history.
"""

from collections.abc import Sequence
from typing import Any

#: Names among ``$1`` that do not resolve to a relation. ``to_regclass`` needs no
#: privilege on the relation and returns NULL (never raises) for a missing one.
_MISSING_TABLES_SQL = (
    "SELECT name FROM unnest($1::text[]) WITH ORDINALITY AS t(name, ord)"
    " WHERE to_regclass(name) IS NULL ORDER BY ord"
)


class SchemaNotMigratedError(RuntimeError):
    """Raised at startup when tables a store needs have not been migrated.

    Attributes:
        missing: The schema-qualified tables that do not exist, in the order
            the store listed them.
    """

    def __init__(self, missing: Sequence[str], owner: str | None = None) -> None:
        self.missing = tuple(missing)
        who = f"{owner} requires" if owner else "Required"
        super().__init__(
            f"{who} table(s) {', '.join(self.missing)} that do not exist: the "
            "database schema has not been migrated. Schema is managed only by "
            "dbmate — run `make db-migrate` locally, or the db-init Helm hook "
            "in a deployed environment, then restart."
        )


async def assert_tables_exist(
    conn: Any, tables: Sequence[str], *, owner: str | None = None
) -> None:
    """Fail unless every table in ``tables`` exists. Issues no DDL.

    Args:
        conn: An asyncpg connection (or anything with an async ``fetch``).
        tables: Schema-qualified table names, e.g. ``"entmoot.sessions"``.
        owner: Name of the component doing the check, for the error message.

    Raises:
        SchemaNotMigratedError: If any table does not exist.
    """
    rows = await conn.fetch(_MISSING_TABLES_SQL, list(tables))
    missing = [row["name"] for row in rows]
    if missing:
        raise SchemaNotMigratedError(missing, owner=owner)

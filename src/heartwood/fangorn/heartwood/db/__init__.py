"""Shared database connection helpers for Fangorn services.

Exposes :func:`build_pool_kwargs`, the single seam services use to opt into IAM
database authentication for their asyncpg pools, plus the synchronous pieces it
is built from (:func:`make_token_minter`, :func:`parse_dsn_target`) for
connection paths that are not asyncpg — the Iceberg catalog's SQLAlchemy engine
and the Spark compaction job's JDBC catalog. :func:`register_jsonb_codec` is
the pool ``init`` hook that lets stores bind and read jsonb as Python values.
:func:`build_pool` is the asyncpg pool factory that combines them with the
shared connect/command timeout defaults.

:func:`assert_tables_exist` is the startup check a store runs in ``initialize()``
instead of creating its own tables: dbmate migrations own the schema, and a
missing table fails startup with :class:`SchemaNotMigratedError`.

:class:`RdsIamPlugin` covers the remaining case: a consumer that builds its own
SQLAlchemy engine from a URL and takes no arguments (MLflow). It is imported on
demand because it needs sqlalchemy, which services that only use asyncpg do not
install.

The asyncpg-backed exports (:func:`build_pool`, :func:`register_jsonb_codec` and
the pool timeout defaults) load on first use for the same reason: the Spark
compaction image installs heartwood without the ``db`` extra and reaches only
the synchronous IAM helpers, through ``fangorn.heartwood.iceberg``.
"""

import importlib
from typing import TYPE_CHECKING, Any

from fangorn.heartwood.db.iam import (
    build_pool_kwargs,
    make_token_minter,
    parse_dsn_target,
)
from fangorn.heartwood.db.schema_check import (
    SchemaNotMigratedError,
    assert_tables_exist,
)

if TYPE_CHECKING:
    from fangorn.heartwood.db.codecs import register_jsonb_codec
    from fangorn.heartwood.db.pool import (
        DEFAULT_COMMAND_TIMEOUT_S,
        DEFAULT_CONNECT_TIMEOUT_S,
        build_pool,
    )
    from fangorn.heartwood.db.sqlalchemy_iam import RdsIamPlugin

# Export name -> the submodule that defines it, imported on first access (PEP 562).
_LAZY_EXPORTS = {
    "DEFAULT_COMMAND_TIMEOUT_S": "fangorn.heartwood.db.pool",
    "DEFAULT_CONNECT_TIMEOUT_S": "fangorn.heartwood.db.pool",
    "build_pool": "fangorn.heartwood.db.pool",
    "register_jsonb_codec": "fangorn.heartwood.db.codecs",
    "RdsIamPlugin": "fangorn.heartwood.db.sqlalchemy_iam",
}

__all__ = [
    "DEFAULT_COMMAND_TIMEOUT_S",
    "DEFAULT_CONNECT_TIMEOUT_S",
    "RdsIamPlugin",
    "SchemaNotMigratedError",
    "assert_tables_exist",
    "build_pool",
    "build_pool_kwargs",
    "make_token_minter",
    "parse_dsn_target",
    "register_jsonb_codec",
]


def __getattr__(name: str) -> Any:
    """Import an asyncpg- or sqlalchemy-backed export on first access.

    Args:
        name: The attribute looked up on the package.

    Returns:
        The export, from the submodule that defines it.

    Raises:
        AttributeError: If ``name`` is not one of the lazy exports.
    """
    module = _LAZY_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(module), name)

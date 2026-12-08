"""IAM database authentication for the Iceberg SQL catalog.

PyIceberg's ``SqlCatalog`` builds its own SQLAlchemy engine from the catalog
URI, so unlike the asyncpg pools (``fangorn.heartwood.db.build_pool_kwargs``) there is
no constructor argument to hand a password provider to. SQLAlchemy's
``do_connect`` event is the seam: it fires once per new DBAPI connection and
lets the listener rewrite the connect parameters, which is where a freshly
minted RDS IAM token goes.

Both catalog consumers (Roots' write path, Xylem's hydration reader) call
:func:`attach_iam_auth` right after constructing the catalog so the two never
authenticate differently.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fangorn.heartwood.db.iam import parse_dsn_target
from fangorn.heartwood.logging import logger

# sqlalchemy is a dependency of the services that construct a SqlCatalog, not
# of heartwood itself — guard the import like boto3 in fangorn.heartwood.db.iam.
try:
    from sqlalchemy import event

    HAS_SQLALCHEMY = True
except ImportError:  # pragma: no cover - exercised via the guard below
    HAS_SQLALCHEMY = False

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from fangorn.heartwood.iceberg.catalog import IcebergCatalogConfig

IAM_SSL_MODE = "require"


def attach_iam_auth(engine: Engine, config: IcebergCatalogConfig) -> bool:
    """Make ``engine`` authenticate with per-connection RDS IAM tokens.

    No-op (returns ``False``) when ``config.iam_auth`` is off, so callers can
    attach unconditionally. When on, registers a ``do_connect`` listener that
    replaces the DBAPI ``password`` with a new token for every connection the
    pool opens — tokens live ~15 minutes, so minting per connection is what lets
    a long-lived pool outlast them — and forces TLS, which IAM auth requires.

    Args:
        engine: The catalog's SQLAlchemy engine (``SqlCatalog.engine``).
        config: Catalog config; supplies the DSN target and region.

    Returns:
        ``True`` when the listener was attached.

    Raises:
        RuntimeError: If ``iam_auth`` is on but boto3 or sqlalchemy is missing.
        ValueError: If ``iam_auth`` is on but the DSN lacks host or user.
    """
    if not config.iam_auth:
        return False

    if not HAS_SQLALCHEMY:
        raise RuntimeError(
            "IAM auth for the Iceberg catalog requires sqlalchemy (a pyiceberg "
            "sql-catalog dependency); it is not installed."
        )

    mint = config.iam_token_minter()
    host, port, user = parse_dsn_target(config.catalog_uri.get_secret_value())

    @event.listens_for(engine, "do_connect")
    def _inject_iam_token(
        dialect: Any, conn_rec: Any, cargs: list[Any], cparams: dict[str, Any]
    ) -> None:
        try:
            cparams["password"] = mint()
        except Exception:
            # Both callers deliberately degrade on a catalog failure (xylem
            # serves cached metadata, Roots falls back to Parquet), so without
            # this the cause of an IAM misconfiguration is never named.
            logger.exception(
                "RDS IAM token mint failed for the Iceberg catalog",
                user=user,
                host=host,
                port=port,
            )
            raise
        cparams.setdefault("sslmode", IAM_SSL_MODE)

    logger.info(
        "Iceberg catalog engine authenticating with RDS IAM tokens",
        url=engine.url.render_as_string(hide_password=True),
    )
    return True

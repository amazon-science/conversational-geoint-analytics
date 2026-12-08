"""IAM database authentication for asyncpg connection pools.

Provides :func:`build_pool_kwargs`, a small seam every Fangorn service routes
its ``asyncpg.create_pool`` call through so a single environment toggle can
switch between static password auth (the default) and IAM database
authentication to the RDS Proxy.

When IAM auth is off the helper is a no-op: it returns ``{"dsn": dsn}`` so the
resulting ``create_pool(**kwargs, ...)`` call is identical to passing the DSN
positionally. When on, it returns an **async callable** ``password`` that
asyncpg awaits once per new connection. RDS IAM auth tokens are short-lived
(~15 min), so minting per-connection lets a long-lived pool survive token
rotation without any refresh bookkeeping. IAM auth also mandates TLS, so
``ssl`` is forced on.

Example:
    from fangorn.heartwood.db import build_pool_kwargs

    pool = await asyncpg.create_pool(
        **build_pool_kwargs(dsn, iam_auth=config.db_iam_auth, region=region),
        min_size=0,
        max_size=10,
    )
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import unquote, urlsplit

from fangorn.heartwood.logging import logger

# boto3 is only required for IAM auth (review/integ). Services that never
# enable the toggle need not depend on it — mirrors fangorn.heartwood.duckdb.pool.
try:
    import boto3

    HAS_BOTO3 = True
except ImportError:  # pragma: no cover - exercised via the guard below
    HAS_BOTO3 = False

DEFAULT_PORT = 5432
DEFAULT_SSL_MODE = "require"


def build_pool_kwargs(
    dsn: str,
    *,
    iam_auth: bool = False,
    region: str | None = None,
    ssl: str = DEFAULT_SSL_MODE,
) -> dict[str, Any]:
    """Build keyword arguments for :func:`asyncpg.create_pool`.

    The result is meant to be splatted into ``create_pool`` alongside each call
    site's existing kwargs (pool sizing, ``init``, ``server_settings``, etc.),
    which it never overrides.

    Args:
        dsn: PostgreSQL connection string. In IAM mode its host/port/user are
            the RDS Proxy endpoint and DB user the token is minted for; its
            password (if any) is ignored — the provider overrides it.
        iam_auth: When ``True``, authenticate with a per-connection IAM token.
        region: AWS region for token signing. When ``None``, boto3 resolves it
            from the environment (``AWS_DEFAULT_REGION`` / ``AWS_REGION``).
        ssl: asyncpg ``ssl`` value used in IAM mode (IAM auth requires TLS).

    Returns:
        ``{"dsn": dsn}`` when ``iam_auth`` is ``False``; otherwise
        ``{"dsn": dsn, "password": <async callable>, "ssl": ssl}``.

    Raises:
        RuntimeError: If ``iam_auth`` is ``True`` but boto3 is not installed.
        ValueError: If ``iam_auth`` is ``True`` but the DSN lacks host or user.
    """
    if not iam_auth:
        return {"dsn": dsn}

    host, port, user = parse_dsn_target(dsn)
    return {
        "dsn": dsn,
        "password": _make_token_provider(
            host=host, port=port, user=user, region=region
        ),
        "ssl": ssl,
    }


def parse_dsn_target(dsn: str) -> tuple[str, int, str]:
    """Extract ``(host, port, user)`` from a PostgreSQL DSN for token minting.

    Raises:
        ValueError: If the DSN lacks a host or a username.
    """
    parts = urlsplit(dsn)
    host = parts.hostname
    user = unquote(parts.username) if parts.username else None
    port = parts.port or DEFAULT_PORT

    if not host or not user:
        raise ValueError(
            "IAM database authentication requires a DSN with host and username; "
            f"got host={host!r}, user={user!r}"
        )
    return host, port, user


def make_token_minter(
    *, host: str, port: int, user: str, region: str | None
) -> Callable[[], str]:
    """Return a no-arg callable that mints a fresh RDS IAM auth token.

    The boto3 RDS client is created once and captured in the closure; each call
    presigns a new short-lived (~15 min) token. This is the synchronous seam
    shared by the asyncpg provider below and by the SQLAlchemy connect hook the
    Iceberg catalog uses (``fangorn.heartwood.iceberg.iam``), so both authenticate the
    same way to the same proxy.

    Raises:
        RuntimeError: If boto3 is not installed.
    """
    if not HAS_BOTO3:
        raise RuntimeError(
            "IAM database authentication requires boto3. Install the "
            "'heartwood[db]' extra or add boto3 to the service dependencies."
        )
    client = boto3.client("rds", region_name=region)
    # generate_db_auth_token accepts Region; when unset it uses the client's
    # resolved region, so only pass it when explicitly provided.
    token_kwargs: dict[str, Any] = {
        "DBHostname": host,
        "Port": port,
        "DBUsername": user,
    }
    if region:
        token_kwargs["Region"] = region

    def _mint() -> str:
        logger.debug(
            "Minting RDS IAM auth token for {user}@{host}:{port}",
            user=user,
            host=host,
            port=port,
        )
        return client.generate_db_auth_token(**token_kwargs)

    return _mint


def _make_token_provider(
    *, host: str, port: int, user: str, region: str | None
) -> Callable[[], Awaitable[str]]:
    """Return a no-arg async callable that mints a fresh RDS IAM auth token.

    asyncpg awaits the returned callable once per new connection, on the
    connection-establishment coroutine.

    Token generation itself is a local SigV4 presign, but botocore resolves and
    refreshes credentials *lazily* on access — under Pod Identity that means a
    blocking HTTP call to the local Pod Identity Agent on first access. Running
    the mint in an executor keeps that off the event loop; it matters most for
    pools with ``min_size=0`` (warden), where connection setup happens on the
    request path.
    """
    mint = make_token_minter(host=host, port=port, user=user, region=region)

    async def _provider() -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, mint)

    return _provider

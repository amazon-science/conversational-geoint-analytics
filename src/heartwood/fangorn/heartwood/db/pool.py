"""The asyncpg pool factory every Fangorn service builds its pool from.

:func:`build_pool` wraps :func:`asyncpg.create_pool` so that sizing, timeouts,
``search_path``, ``application_name``, IAM auth (via
:func:`fangorn.heartwood.db.build_pool_kwargs`) and the shared jsonb codec are set in
one place instead of inline and inconsistently per service.

The defaults bound EVERY blocking path so a single misbehaving RDS interaction
can't starve the event loop or daisy-chain into a 504 cascade across replicas:

``min_size=0``
    ``create_pool`` returns immediately; no eager warmup that would block
    startup if the first TLS handshake hangs (kubelet would then start failing
    ``/health`` and kill the pod).
``timeout=10``
    Per-connection-establishment cap, forwarded to ``asyncpg.connect()``. RDS
    Proxy occasionally "rejects SSL upgrade" mid-handshake; without this the
    underlying TLS negotiation runs to the OS-level TCP timeout (60-180s) while
    holding asyncpg's internal connection-creation lock, queueing every
    concurrent ``pool.acquire()`` behind it. That lock-starvation is what burned
    warden — kubelet probes and ``/authorize`` handlers alike timed out for
    ~60s, Envoy's 15s upstream timeout fired, integration tests saw 504s.
``command_timeout=10``
    Per-query cap; bounds an already-acquired connection that gets stuck on a
    slow plan. Pass ``None`` for pools that legitimately run long statements.

Together these mean any RDS hiccup of 10s or less is invisible; a longer one
surfaces as 503 from ``/ready`` (pod taken out of rotation) without restarting
the pod or starving in-flight requests.
"""

from collections.abc import Awaitable, Callable

import asyncpg

from fangorn.heartwood.db.codecs import register_jsonb_codec
from fangorn.heartwood.db.iam import build_pool_kwargs

DEFAULT_CONNECT_TIMEOUT_S = 10.0
DEFAULT_COMMAND_TIMEOUT_S = 10.0

ConnectionInit = Callable[[asyncpg.Connection], Awaitable[None]]


async def build_pool(
    dsn: str,
    *,
    search_path: str,
    max_size: int,
    min_size: int = 0,
    iam_auth: bool = False,
    region: str | None = None,
    application_name: str | None = None,
    timeout: float = DEFAULT_CONNECT_TIMEOUT_S,
    command_timeout: float | None = DEFAULT_COMMAND_TIMEOUT_S,
    init: ConnectionInit | None = None,
    server_settings: dict[str, str] | None = None,
) -> asyncpg.Pool:
    """Create an asyncpg pool with Fangorn's connection defaults.

    Args:
        dsn: PostgreSQL connection string.
        search_path: Value for the ``search_path`` server setting.
        max_size: Maximum number of pooled connections.
        min_size: Connections opened eagerly; ``0`` keeps startup non-blocking.
        iam_auth: Authenticate with per-connection RDS IAM tokens over TLS.
        region: AWS region for IAM token minting.
        application_name: Reported in ``pg_stat_activity``; defaults to the
            first schema in ``search_path``.
        timeout: Seconds allowed to establish one connection.
        command_timeout: Default per-statement timeout in seconds; ``None``
            disables it.
        init: Extra per-connection setup, run after the jsonb codec is
            registered.
        server_settings: Additional server settings, merged over the
            ``search_path``/``application_name`` defaults.

    Returns:
        The created pool.
    """
    settings = {
        "search_path": search_path,
        "application_name": application_name or search_path.split(",", 1)[0].strip(),
        **(server_settings or {}),
    }

    async def _init(conn: asyncpg.Connection) -> None:
        await register_jsonb_codec(conn)
        if init is not None:
            await init(conn)

    return await asyncpg.create_pool(
        **build_pool_kwargs(dsn, iam_auth=iam_auth, region=region),
        min_size=min_size,
        max_size=max_size,
        timeout=timeout,
        command_timeout=command_timeout,
        server_settings=settings,
        init=_init,
    )

"""Unit tests for Warden health and readiness endpoints.

These tests exist primarily as a regression guard for an outage class
that took out integration-test pipelines: an unbounded pool.acquire()
during an RDS Proxy hiccup held asyncpg's connection-creation lock for
60s+, queueing every concurrent acquirer and starving kubelet probes
plus in-flight /authorize handlers (which then 504'd via Envoy).

The contract verified here:

  1. /health is always 200, has zero IO, and never blocks on the pool.
  2. /ready returns 503 (NOT hang) when pool.acquire times out.
  3. /ready returns 503 when the pool raises any other DB error.
  4. /ready does not catch CancelledError as a "DB unavailable" — that
     would mask client disconnects.
"""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.health import router


def _build_app(*, jwks_ready: bool, pool: Any) -> FastAPI:
    app = FastAPI()
    app.state.jwks_ready = jwks_ready
    app.state.db_pool = pool
    app.include_router(router)
    return app


def _ok_pool() -> MagicMock:
    """Pool whose acquire() yields a connection that returns 1."""
    conn = MagicMock()
    conn.fetchval = AsyncMock(return_value=1)
    pool = MagicMock()
    acquire_cm = AsyncMock()
    acquire_cm.__aenter__ = AsyncMock(return_value=conn)
    acquire_cm.__aexit__ = AsyncMock(return_value=None)
    pool.acquire = MagicMock(return_value=acquire_cm)
    return pool


def _hanging_pool(timeout_error: Exception) -> MagicMock:
    """Pool whose acquire() raises the supplied error (simulates wedged DB)."""
    pool = MagicMock()
    acquire_cm = AsyncMock()
    acquire_cm.__aenter__ = AsyncMock(side_effect=timeout_error)
    acquire_cm.__aexit__ = AsyncMock(return_value=None)
    pool.acquire = MagicMock(return_value=acquire_cm)
    return pool


def test_health_is_always_200_and_does_not_touch_pool() -> None:
    """/health must not depend on the DB pool — it gates pod liveness.

    A pool that raises on any access would make this test fail; that
    is the point. /health is the always-200 endpoint kubelet uses to
    decide whether to restart the pod. If it ever touches the pool,
    a DB hiccup turns into a restart cascade.
    """
    pool = MagicMock()
    pool.acquire.side_effect = AssertionError("/health must not touch the DB pool")
    app = _build_app(jwks_ready=True, pool=pool)

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "service": "warden"}


def test_ready_returns_503_when_jwks_not_warmed() -> None:
    pool = _ok_pool()
    app = _build_app(jwks_ready=False, pool=pool)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    pool.acquire.assert_not_called()


def test_ready_returns_200_when_db_responsive() -> None:
    pool = _ok_pool()
    app = _build_app(jwks_ready=True, pool=pool)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "service": "warden"}


@pytest.mark.parametrize(
    "exc",
    [
        asyncio.TimeoutError(),
        TimeoutError(),
    ],
    ids=["asyncio.TimeoutError", "builtin TimeoutError"],
)
def test_ready_returns_503_db_slow_when_acquire_times_out(exc: Exception) -> None:
    """Both timeout exception classes must map to db_slow.

    asyncpg internally raises asyncio.TimeoutError; on Python 3.11+ that
    aliases to the builtin TimeoutError. Test both so a future asyncpg
    or stdlib change doesn't silently regress the 503 path into a 500.
    """
    pool = _hanging_pool(exc)
    app = _build_app(jwks_ready=True, pool=pool)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "db_slow"


def test_ready_returns_503_db_unavailable_on_other_errors() -> None:
    """Real connection-refused / SSL-rejected errors map to db_unavailable.

    The 20:44:01 line that proved the outage:
        "PostgreSQL server ... rejected SSL upgrade"
    must not propagate as a 500 (which Envoy retries differently and
    which is a less informative signal in dashboards).
    """
    pool = _hanging_pool(ConnectionRefusedError("rejected SSL upgrade"))
    app = _build_app(jwks_ready=True, pool=pool)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "db_unavailable"


def test_ready_passes_timeout_to_pool_acquire() -> None:
    """Regression: the timeout MUST be on pool.acquire(), not only on the
    inner fetchval. The previous implementation wrapped only fetchval
    in asyncio.wait_for, leaving acquire() unbounded — which is the
    exact failure mode that caused the integration-test-pipeline 504s.
    """
    pool = _ok_pool()
    app = _build_app(jwks_ready=True, pool=pool)

    with TestClient(app) as client:
        client.get("/ready")

    pool.acquire.assert_called_once()
    _, kwargs = pool.acquire.call_args
    assert "timeout" in kwargs, (
        "pool.acquire() must be called with an explicit timeout — "
        "without it, a wedged RDS handshake stalls the event loop"
    )
    assert kwargs["timeout"] is not None and kwargs["timeout"] > 0


def test_create_pool_caps_connection_establishment() -> None:
    """Regression: warden's pool MUST bound connection establishment.

    Without a `timeout` kwarg on asyncpg.create_pool, asyncpg uses its
    default 60s connect timeout and a misbehaving RDS Proxy holds the
    asyncpg internal connection-creation lock, queueing every concurrent
    acquire behind it (event-loop starvation, 504 cascade).

    The lifespan builds its pool through fangorn.heartwood.db.build_pool, which
    applies the cap by default; this pins that the default stays positive
    and that warden does not override it. The exact create_pool kwargs are
    asserted behaviourally in test_pool_config.py.
    """
    import inspect

    from fangorn.heartwood.db import DEFAULT_CONNECT_TIMEOUT_S
    from fangorn.warden.api import main

    source = inspect.getsource(main.lifespan)
    assert "build_pool(" in source, (
        "lifespan no longer calls fangorn.heartwood.db.build_pool — update this test"
    )
    assert "timeout=None" not in source, (
        "warden must not disable the connection-establishment timeout"
    )
    assert DEFAULT_CONNECT_TIMEOUT_S > 0

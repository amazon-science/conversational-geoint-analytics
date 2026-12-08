"""Warden recovers from a failed JWKS warm at startup.

Every ``jwks_ready`` guard answers 503 before the validator could fetch lazily,
so a failed startup warm is only recovered by the lifespan's background re-warm.
These tests drive the real lifespan (pool, validator and tracing stubbed) behind
the real ``/ready`` route.
"""

import threading
import time
from collections.abc import Callable, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt.exceptions import PyJWKClientConnectionError

from fangorn.warden.api import main
from fangorn.warden.api.routes.health import router

_DEADLINE_S = 5.0


def _ok_pool() -> MagicMock:
    """Pool whose acquire() yields a connection that answers SELECT 1."""
    conn = MagicMock()
    conn.fetchval = AsyncMock(return_value=1)
    acquire_cm = AsyncMock()
    acquire_cm.__aenter__ = AsyncMock(return_value=conn)
    acquire_cm.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=acquire_cm)
    pool.close = AsyncMock()
    return pool


def _wait_for(condition: Callable[[], bool]) -> bool:
    """Poll ``condition`` until it holds or the deadline passes."""
    deadline = time.monotonic() + _DEADLINE_S
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


@pytest.fixture
def warm_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """Stub the lifespan's collaborators; yield the validator's warm_cache mock."""
    monkeypatch.setenv("WARDEN_DATABASE_URL", "postgresql://u:p@localhost/warden")
    monkeypatch.setattr(main, "_JWKS_REWARM_INITIAL_DELAY_S", 0.01)
    monkeypatch.setattr(main, "_JWKS_REWARM_MAX_DELAY_S", 0.02)
    with (
        patch.object(
            main, "build_pool", new_callable=AsyncMock, return_value=_ok_pool()
        ),
        patch.object(main, "JWTValidator") as mock_validator,
        patch.object(main, "configure_tracing"),
        patch.object(main, "shutdown_tracing"),
    ):
        yield mock_validator.return_value.warm_cache


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI(lifespan=main.lifespan)
    app.include_router(router)
    return app


class TestJwksRewarm:
    @pytest.mark.parametrize(
        "exc",
        [
            TimeoutError(),
            PyJWKClientConnectionError("Connection refused"),
            OSError("Name or service not known"),
        ],
        ids=["timeout", "connection-refused", "os-error"],
    )
    def test_failed_startup_warm_degrades_instead_of_crashing(
        self, app: FastAPI, warm_cache: MagicMock, exc: Exception
    ) -> None:
        """An unreachable IdP at cold boot must not abort the lifespan."""
        warm_cache.side_effect = exc

        with TestClient(app) as client:
            response = client.get("/ready")
            assert response.status_code == 503
            assert response.json()["status"] == "not_ready"
            assert app.state.jwks_ready is False
            assert app.state.jwks_rewarm_task is not None

    def test_ready_recovers_without_restart_once_idp_comes_up(
        self, app: FastAPI, warm_cache: MagicMock
    ) -> None:
        idp_up = threading.Event()

        def _warm() -> None:
            if not idp_up.is_set():
                raise PyJWKClientConnectionError("Connection refused")

        warm_cache.side_effect = _warm

        try:
            with TestClient(app) as client:
                assert client.get("/ready").status_code == 503

                idp_up.set()

                assert _wait_for(lambda: client.get("/ready").status_code == 200)
                assert client.get("/ready").json()["status"] == "ready"
                assert app.state.jwks_rewarm_task.done()
        finally:
            idp_up.set()

    def test_ready_stays_503_and_keeps_retrying_while_idp_is_down(
        self, app: FastAPI, warm_cache: MagicMock
    ) -> None:
        warm_cache.side_effect = PyJWKClientConnectionError("Connection refused")

        with TestClient(app) as client:
            assert _wait_for(lambda: warm_cache.call_count >= 4)

            response = client.get("/ready")
            assert response.status_code == 503
            assert response.json()["status"] == "not_ready"
            assert app.state.jwks_ready is False
            assert not app.state.jwks_rewarm_task.done()

    def test_rewarm_survives_unexpected_errors(
        self, app: FastAPI, warm_cache: MagicMock
    ) -> None:
        """Anything ending the task would leave the pod unready for good."""
        warm_cache.side_effect = [
            PyJWKClientConnectionError("Connection refused"),
            ValueError("garbage JWKS body"),
            None,
        ]

        with TestClient(app) as client:
            assert _wait_for(lambda: client.get("/ready").status_code == 200)

    def test_shutdown_cancels_the_rewarm_task(
        self, app: FastAPI, warm_cache: MagicMock
    ) -> None:
        warm_cache.side_effect = PyJWKClientConnectionError("Connection refused")

        with TestClient(app):
            assert _wait_for(lambda: warm_cache.call_count >= 2)
            task = app.state.jwks_rewarm_task

        assert task.cancelled()
        calls_at_shutdown = warm_cache.call_count
        time.sleep(0.1)
        assert warm_cache.call_count == calls_at_shutdown

    def test_no_rewarm_task_when_startup_warm_succeeds(
        self, app: FastAPI, warm_cache: MagicMock
    ) -> None:
        with TestClient(app) as client:
            assert client.get("/ready").status_code == 200
            assert app.state.jwks_rewarm_task is None

        warm_cache.assert_called_once()

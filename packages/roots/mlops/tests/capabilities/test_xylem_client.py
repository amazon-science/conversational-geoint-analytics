"""Tests for the Xylem refresh client."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.mlops.capabilities.clients.xylem import XylemRefreshClient


class _VirtualClock:
    """A monotonic clock the backoff sleep advances, so deadline logic runs
    without real waits.

    ``sleep`` records each backoff and advances ``now`` by it; ``monotonic``
    reads ``now``. Both are patched onto the client's module-local names (not
    the stdlib globals), so only this client's timing is virtualized.
    """

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Virtualize the client's clock + backoff sleep. Request it to assert the
    backoff schedule or reason about the deadline."""
    c = _VirtualClock()
    monkeypatch.setattr(
        "fangorn.roots.mlops.capabilities.clients.xylem.monotonic", c.monotonic
    )
    monkeypatch.setattr("fangorn.roots.mlops.capabilities.clients.xylem.sleep", c.sleep)
    return c


def _ok_response(tool_names: tuple[str, ...] = ()) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.is_error = False
    resp.status_code = 200
    resp.json.return_value = {
        "server_id": "roots-mlops-capabilities",
        "tools": [{"name": name} for name in tool_names],
        "tool_count": len(tool_names),
    }
    return resp


def _error_response(status_code: int = 500) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.is_error = True
    resp.status_code = status_code
    resp.text = "boom"
    return resp


class TestRefreshSelf:
    @pytest.mark.asyncio
    async def test_publishes_to_self_route_with_auth_headers(self):
        client = XylemRefreshClient(base_url="http://xylem")
        client._client.post = AsyncMock(return_value=_ok_response())

        published = await client.refresh_self(
            "roots-mlops-capabilities",
            auth_headers={"Authorization": "Bearer t"},
        )

        assert published is True
        client._client.post.assert_awaited_once()
        args, kwargs = client._client.post.await_args
        assert (
            args[0] == "/api/v1/gateway/servers/roots-mlops-capabilities/refresh/self"
        )
        assert kwargs["headers"] == {"Authorization": "Bearer t"}

    @pytest.mark.asyncio
    async def test_transient_error_is_retried_then_recovers(self):
        client = XylemRefreshClient(base_url="http://xylem")
        client._client.post = AsyncMock(
            side_effect=[httpx.ConnectError("down"), _ok_response()]
        )

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is True
        assert client._client.post.await_count == 2

    @pytest.mark.asyncio
    async def test_transient_403_is_retried_then_recovers(self):
        client = XylemRefreshClient(base_url="http://xylem")
        client._client.post = AsyncMock(
            side_effect=[_error_response(403), _ok_response()]
        )

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is True
        assert client._client.post.await_count == 2

    @pytest.mark.asyncio
    async def test_persistent_transport_error_returns_false_without_raising(self):
        client = XylemRefreshClient(base_url="http://xylem", max_attempts=4)
        client._client.post = AsyncMock(side_effect=httpx.ConnectError("down"))

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is False
        assert client._client.post.await_count == 4

    @pytest.mark.asyncio
    async def test_persistent_non_2xx_exhausts_attempts_on_backoff_schedule(
        self, clock
    ):
        client = XylemRefreshClient(base_url="http://xylem", max_attempts=4)
        client._client.post = AsyncMock(return_value=_error_response(500))

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is False
        assert client._client.post.await_count == 4
        assert clock.sleeps == [1.5, 3.0, 4.5]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status_code", [408, 429, 500])
    async def test_retryable_status_is_retried(self, status_code):
        client = XylemRefreshClient(base_url="http://xylem", max_attempts=4)
        client._client.post = AsyncMock(return_value=_error_response(status_code))

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is False
        assert client._client.post.await_count == 4

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status_code", [401, 404])
    async def test_non_retryable_status_fails_fast(self, status_code):
        client = XylemRefreshClient(base_url="http://xylem", max_attempts=4)
        client._client.post = AsyncMock(return_value=_error_response(status_code))

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is False
        client._client.post.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("listed", "answer", "expected"),
        [
            (True, ("weather",), True),
            (True, ("other",), False),
            (False, ("other",), True),
            (False, ("weather",), False),
        ],
    )
    async def test_an_accepted_publish_counts_only_with_the_expected_listing(
        self, listed, answer, expected
    ):
        client = XylemRefreshClient(base_url="http://xylem", max_attempts=4)
        client._client.post = AsyncMock(return_value=_ok_response(answer))

        published = await client.refresh_self(
            "roots-mlops-capabilities",
            auth_headers={},
            capability="weather",
            listed=listed,
        )

        assert published is expected
        assert client._client.post.await_count == (1 if expected else 4)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer",
        [ValueError("not json"), {"tool_count": 1}, {"tools": ["weather"]}],
        ids=["not-json", "no-tools", "tools-not-objects"],
    )
    async def test_an_unreadable_answer_is_a_failed_publish(self, answer):
        resp = _ok_response()
        if isinstance(answer, Exception):
            resp.json.side_effect = answer
        else:
            resp.json.return_value = answer
        client = XylemRefreshClient(base_url="http://xylem", max_attempts=4)
        client._client.post = AsyncMock(return_value=resp)

        published = await client.refresh_self(
            "roots-mlops-capabilities",
            auth_headers={},
            capability="weather",
            listed=True,
        )

        assert published is False
        assert client._client.post.await_count == 4

    @pytest.mark.asyncio
    async def test_a_missing_listing_is_retried_then_recovers(self):
        client = XylemRefreshClient(base_url="http://xylem")
        client._client.post = AsyncMock(
            side_effect=[_ok_response(), _ok_response(("weather",))]
        )

        published = await client.refresh_self(
            "roots-mlops-capabilities",
            auth_headers={},
            capability="weather",
            listed=True,
        )

        assert published is True
        assert client._client.post.await_count == 2

    @pytest.mark.asyncio
    async def test_deadline_stops_retries_and_shrinks_per_attempt_timeout(self):
        client = XylemRefreshClient(
            base_url="http://xylem",
            max_attempts=4,
            backoff_seconds=1.5,
            deadline_seconds=2.0,
        )
        client._client.post = AsyncMock(return_value=_error_response(500))

        published = await client.refresh_self(
            "roots-mlops-capabilities", auth_headers={}
        )

        assert published is False
        assert client._client.post.await_count == 2
        timeouts = [c.kwargs["timeout"] for c in client._client.post.await_args_list]
        assert timeouts == [2.0, 0.5]

"""Static guard: cached access tokens are renewed before they expire."""

from __future__ import annotations

import pytest
from fixtures.auth_provider import RENEW_BEFORE_EXPIRY_S, TokenCache

pytestmark = pytest.mark.static


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


class TestTokenCache:
    def test_a_fresh_token_is_reused(self, clock: FakeClock):
        cache = TokenCache(clock)
        cache.put("admin", {"access_token": "t1", "expires_in": 3600})
        clock.now += 3600 - RENEW_BEFORE_EXPIRY_S - 1
        assert cache.get("admin") == "t1"

    def test_a_token_near_expiry_is_not_handed_out(self, clock: FakeClock):
        cache = TokenCache(clock)
        cache.put("admin", {"access_token": "t1", "expires_in": 3600})
        clock.now += 3600 - RENEW_BEFORE_EXPIRY_S
        assert cache.get("admin") is None

    def test_tokens_are_kept_per_key(self, clock: FakeClock):
        cache = TokenCache(clock)
        cache.put("admin", {"access_token": "a", "expires_in": 3600})
        assert cache.get("analyst") is None
        assert cache.get("admin") == "a"

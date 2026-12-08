"""ToolPolicyEnforcer: scoped per-user rate windows, caching, outages."""

import asyncio
from unittest.mock import patch

import pytest

from fangorn.entmoot.application.tool_policy import ToolPolicyEnforcer
from fangorn.entmoot.application.worker import WorkerLoop
from fangorn.entmoot.domain.models.tool_controls import (
    DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE,
    DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE,
    ToolControlSettings,
    ToolRateLimit,
    ToolRateLimitDefaults,
)
from fangorn.entmoot.domain.tool_policy import ToolRateLimitedError
from fangorn.heartwood.exceptions import ErrorCode, FangornError


class FakeStore:
    def __init__(self, settings: ToolControlSettings | None = None) -> None:
        self.settings = settings or ToolControlSettings()
        self.reads = 0
        self.fail = False

    async def get(self) -> ToolControlSettings:
        self.reads += 1
        if self.fail:
            raise ConnectionError("db down")
        return self.settings


class FakeCounter:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.fail = False

    async def increment(self, key: str, *, ttl_seconds: int) -> int:
        if self.fail:
            raise ConnectionError("valkey down")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


class HangingCounter:
    """A counter whose backend never answers (a Valkey that has stopped replying)."""

    async def increment(self, key: str, *, ttl_seconds: int) -> int:
        await asyncio.sleep(30)
        return 0


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


TOOL = "roots-geospatial-ogc_Query"


def _settings(per_minute=100, servers=None, tools=None) -> ToolControlSettings:
    return ToolControlSettings(
        rate_limit=ToolRateLimit(calls_per_minute=per_minute),
        server_rate_limits=servers or {},
        tool_rate_limits=tools or {},
    )


def _enforcer(
    store, counter=None, clock=None, ttl=5.0, counter_timeout_s=2.0
) -> ToolPolicyEnforcer:
    clock = clock or Clock()
    return ToolPolicyEnforcer(
        store,
        counter,
        cache_ttl_s=ttl,
        counter_timeout_s=counter_timeout_s,
        monotonic=clock,
        wall_clock=clock,
    )


class TestRateLimit:
    @pytest.mark.asyncio
    async def test_calls_within_limit_pass_and_next_is_refused(self):
        enforcer = _enforcer(FakeStore(_settings(per_minute=3)), FakeCounter())
        for _ in range(3):
            await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == 3
        assert 1 <= caught.value.retry_after_s <= 61

    @pytest.mark.asyncio
    async def test_principals_are_counted_separately(self):
        enforcer = _enforcer(FakeStore(_settings(per_minute=1)), FakeCounter())
        await enforcer.check_rate("user-1", TOOL)
        await enforcer.check_rate("user-2", TOOL)
        with pytest.raises(ToolRateLimitedError):
            await enforcer.check_rate("user-1", TOOL)

    @pytest.mark.asyncio
    async def test_new_window_resets_the_allowance(self):
        clock = Clock(now=60_000.0)
        enforcer = _enforcer(
            FakeStore(_settings(per_minute=1)), FakeCounter(), clock=clock
        )
        await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError):
            await enforcer.check_rate("user-1", TOOL)
        clock.now += 60
        await enforcer.check_rate("user-1", TOOL)

    @pytest.mark.asyncio
    async def test_default_tool_limit_applies_when_none_is_stored(self):
        enforcer = _enforcer(FakeStore(), FakeCounter())
        for _ in range(DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE):
            await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE
        assert caught.value.scope == f"tool '{TOOL}'"
        # Another tool has its own default allowance.
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_Other")

    @pytest.mark.asyncio
    async def test_stored_tool_limit_overrides_the_default_both_ways(self):
        enforcer = _enforcer(
            FakeStore(_settings(per_minute=1000, tools={TOOL: 150})), FakeCounter()
        )
        for _ in range(150):
            await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == 150

    @pytest.mark.asyncio
    async def test_default_server_limit_binds_once_the_global_one_is_raised(self):
        enforcer = _enforcer(
            FakeStore(_settings(per_minute=10_000_000)), counter := FakeCounter()
        )
        window = int(Clock()() // 60)
        # The server has already seen all but one of its default allowance.
        counter.counts[f"toolrate:user-1:server:roots-geospatial-ogc:{window}"] = (
            DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE - 1
        )
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_Fresh")
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", "roots-geospatial-ogc_Fresh")
        assert caught.value.scope == "server 'roots-geospatial-ogc'"

    @pytest.mark.asyncio
    async def test_no_counter_or_principal_means_unlimited(self):
        store = FakeStore(_settings(per_minute=1))
        no_counter = _enforcer(store, None)
        await no_counter.check_rate("user-1", TOOL)
        await no_counter.check_rate("user-1", TOOL)
        with_counter = _enforcer(store, FakeCounter())
        await with_counter.check_rate(None, TOOL)
        await with_counter.check_rate(None, TOOL)

    @pytest.mark.asyncio
    async def test_counter_outage_lets_the_call_through(self):
        counter = FakeCounter()
        counter.fail = True
        enforcer = _enforcer(FakeStore(_settings(per_minute=1)), counter)
        await enforcer.check_rate("user-1", TOOL)
        await enforcer.check_rate("user-1", TOOL)


class TestCounterOutage:
    @pytest.mark.asyncio
    async def test_a_counter_that_never_answers_fails_open_within_the_deadline(self):
        enforcer = _enforcer(
            FakeStore(_settings(per_minute=1)),
            HangingCounter(),
            counter_timeout_s=0.05,
        )
        started = asyncio.get_running_loop().time()
        with patch("fangorn.entmoot.application.tool_policy.logger"):
            await enforcer.check_rate("user-1", TOOL)
            await enforcer.check_rate("user-1", TOOL)
        assert asyncio.get_running_loop().time() - started < 1.0

    @pytest.mark.asyncio
    async def test_the_deadline_covers_all_of_a_calls_counters_together(self):
        completed: list[str] = []

        class SlowCounter:
            async def increment(self, key: str, *, ttl_seconds: int) -> int:
                await asyncio.sleep(0.2)
                completed.append(key)
                return 1

        # Three counters at 0.2s each; a 0.3s deadline per increment would let all
        # three finish (0.6s), a 0.3s deadline for the whole charge cuts it off
        # after the first.
        enforcer = _enforcer(
            FakeStore(
                _settings(tools={TOOL: 10}, servers={"roots-geospatial-ogc": 10})
            ),
            SlowCounter(),
            counter_timeout_s=0.3,
        )
        with patch("fangorn.entmoot.application.tool_policy.logger"):
            await enforcer.check_rate("user-1", TOOL)
        assert len(completed) == 1

    @pytest.mark.asyncio
    async def test_the_outage_is_logged_once_per_ttl_not_once_per_call(self):
        clock = Clock()
        counter = FakeCounter()
        counter.fail = True
        enforcer = _enforcer(FakeStore(_settings(per_minute=1)), counter, clock=clock)
        with patch("fangorn.entmoot.application.tool_policy.logger") as log:
            for _ in range(5):
                await enforcer.check_rate("user-1", TOOL)
            assert log.exception.call_count == 1
            clock.now += 6
            await enforcer.check_rate("user-1", TOOL)
            assert log.exception.call_count == 2


class HangingStore:
    """A settings store whose query never returns (a stalled Postgres read)."""

    async def get(self) -> ToolControlSettings:
        await asyncio.sleep(30)
        return ToolControlSettings()


class TestSettingsReadDeadline:
    @pytest.mark.asyncio
    async def test_a_stalled_read_falls_back_to_defaults_within_the_deadline(self):
        enforcer = ToolPolicyEnforcer(
            HangingStore(),
            FakeCounter(),
            defaults=ToolRateLimitDefaults(tool=2, server=100_000),
            settings_timeout_s=0.05,
        )
        started = asyncio.get_running_loop().time()
        with patch("fangorn.entmoot.application.tool_policy.logger"):
            await enforcer.check_rate("user-1", TOOL)
            await enforcer.check_rate("user-1", TOOL)
            with pytest.raises(ToolRateLimitedError) as caught:
                await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == 2
        assert asyncio.get_running_loop().time() - started < 1.0

    @pytest.mark.asyncio
    async def test_concurrent_calls_wait_for_one_deadline_not_one_each(self):
        enforcer = ToolPolicyEnforcer(
            HangingStore(), FakeCounter(), settings_timeout_s=0.2
        )
        started = asyncio.get_running_loop().time()
        with patch("fangorn.entmoot.application.tool_policy.logger"):
            await asyncio.gather(*[
                enforcer.check_rate(f"user-{i}", TOOL) for i in range(10)
            ])
        # Serialised behind the lock at 0.2s each this would take ~2s.
        assert asyncio.get_running_loop().time() - started < 1.0

    @pytest.mark.asyncio
    async def test_a_stalled_refresh_keeps_the_last_known_settings(self):
        clock = Clock()
        store = FakeStore(_settings(per_minute=1))
        enforcer = ToolPolicyEnforcer(
            store,
            FakeCounter(),
            cache_ttl_s=5.0,
            settings_timeout_s=0.05,
            monotonic=clock,
            wall_clock=clock,
        )
        await enforcer.settings()
        store.get = HangingStore().get  # the next refresh stalls
        clock.now += 10
        with patch("fangorn.entmoot.application.tool_policy.logger"):
            await enforcer.check_rate("user-1", TOOL)
            with pytest.raises(ToolRateLimitedError) as caught:
                await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == 1


class TestRefusalError:
    @pytest.mark.asyncio
    async def test_refusal_is_a_coded_fangorn_error_carrying_the_retry_hint(self):
        enforcer = _enforcer(FakeStore(_settings(per_minute=1)), FakeCounter())
        await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", TOOL)
        error = caught.value
        assert isinstance(error, FangornError)
        assert error.error_code is ErrorCode.RATE_LIMITED
        assert 1 <= error.retry_after_s <= 61
        assert error.details == {
            "limit": 1,
            "retry_after_s": error.retry_after_s,
            "scope": "this user",
        }

    def test_the_worker_classifies_it_as_rate_limited(self):
        error = ToolRateLimitedError(limit=5, retry_after_s=12, scope="tool 'x_y'")
        assert WorkerLoop._extract_error_code(error) == "RATE_LIMITED"


class TestScopedRateLimits:
    @pytest.mark.asyncio
    async def test_tool_limit_refuses_that_tool_only(self):
        enforcer = _enforcer(
            FakeStore(_settings(tools={"roots-geospatial-ogc_Query": 1})), FakeCounter()
        )
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_Query")
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", "roots-geospatial-ogc_Query")
        assert caught.value.scope == "tool 'roots-geospatial-ogc_Query'"
        assert "tool 'roots-geospatial-ogc_Query'" in str(caught.value)
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_Other")
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_Other")

    @pytest.mark.asyncio
    async def test_server_limit_is_shared_by_all_its_tools(self):
        enforcer = _enforcer(
            FakeStore(_settings(servers={"roots-geospatial-ogc": 2})), FakeCounter()
        )
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_A")
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_B")
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", "roots-geospatial-ogc_C")
        assert caught.value.scope == "server 'roots-geospatial-ogc'"
        await enforcer.check_rate("user-1", "roots-geospatial-esri_A")

    @pytest.mark.asyncio
    async def test_global_ceiling_still_covers_every_tool(self):
        enforcer = _enforcer(
            FakeStore(_settings(per_minute=2, servers={"roots-geospatial-ogc": 100})),
            FakeCounter(),
        )
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_A")
        await enforcer.check_rate("user-1", "roots-geospatial-esri_A")
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", "roots-geospatial-ogc_A")
        assert caught.value.scope == "this user"

    @pytest.mark.asyncio
    async def test_a_call_refused_by_a_narrow_limit_does_not_spend_the_global_one(
        self,
    ):
        counter = FakeCounter()
        enforcer = _enforcer(
            FakeStore(_settings(tools={"roots-geospatial-ogc_Query": 1})), counter
        )
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_Query")
        for _ in range(3):
            with pytest.raises(ToolRateLimitedError):
                await enforcer.check_rate("user-1", "roots-geospatial-ogc_Query")
        global_counts = [v for k, v in counter.counts.items() if ":all:" in k]
        assert global_counts == [1]

    @pytest.mark.asyncio
    async def test_limits_are_per_principal(self):
        enforcer = _enforcer(
            FakeStore(_settings(servers={"roots-geospatial-ogc": 1})), FakeCounter()
        )
        await enforcer.check_rate("user-1", "roots-geospatial-ogc_A")
        await enforcer.check_rate("user-2", "roots-geospatial-ogc_A")
        with pytest.raises(ToolRateLimitedError):
            await enforcer.check_rate("user-1", "roots-geospatial-ogc_A")


class TestSettingsCache:
    @pytest.mark.asyncio
    async def test_reads_are_cached_until_the_ttl_then_refreshed(self):
        clock = Clock()
        store = FakeStore(_settings(per_minute=1000))
        enforcer = _enforcer(store, FakeCounter(), clock=clock, ttl=5.0)
        await enforcer.check_rate("user-1", TOOL)
        await enforcer.check_rate("user-1", TOOL)
        assert store.reads == 1

        store.settings = _settings(per_minute=2)
        await enforcer.check_rate("user-1", TOOL)  # still the cached ceiling
        clock.now += 6
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == 2
        assert store.reads == 2

    @pytest.mark.asyncio
    async def test_store_outage_keeps_last_known_settings(self):
        clock = Clock()
        store = FakeStore(_settings(per_minute=1))
        enforcer = _enforcer(store, FakeCounter(), clock=clock)
        await enforcer.settings()
        store.fail = True
        clock.now += 10
        await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError):
            await enforcer.check_rate("user-1", TOOL)

    @pytest.mark.asyncio
    async def test_store_outage_before_any_read_uses_the_configured_defaults(self):
        store = FakeStore()
        store.fail = True
        enforcer = ToolPolicyEnforcer(
            store,
            FakeCounter(),
            defaults=ToolRateLimitDefaults(tool=2, server=100_000),
        )
        await enforcer.check_rate("user-1", TOOL)
        await enforcer.check_rate("user-1", TOOL)
        with pytest.raises(ToolRateLimitedError) as caught:
            await enforcer.check_rate("user-1", TOOL)
        assert caught.value.limit == 2

"""Enforcement of the platform tool controls at the sandbox invoker.

Every sandbox tool call funnels through ``SDKToolInvoker``, so that is where an
administrator's decisions bite: each principal's calls are counted against
per-minute ceilings (per tool, per server and global) shared across worker
replicas.

The settings are read through a short cache. A running execution picks up an
admin change within ``cache_ttl_s`` without a Postgres round-trip per tool call.
If the store cannot be read the last good settings (or, before any read, the
configured defaults) stay in force: the controls only narrow what is allowed, and
an outage in the settings table must not take every tool away from every user.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from fangorn.entmoot.domain.interfaces.tool_call_counter import IToolCallCounter
from fangorn.entmoot.domain.interfaces.tool_settings_store import IToolSettingsStore
from fangorn.entmoot.domain.models.tool_controls import (
    ToolControlSettings,
    ToolRateLimitDefaults,
)
from fangorn.entmoot.domain.tool_policy import ToolRateLimitedError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.naming import decode_qualified_name

RATE_WINDOW_SECONDS = 60
DEFAULT_CACHE_TTL_SECONDS = 5.0
DEFAULT_COUNTER_TIMEOUT_SECONDS = 2.0
DEFAULT_SETTINGS_TIMEOUT_SECONDS = 2.0


class ToolPolicyEnforcer:
    """Applies the stored tool controls to individual tool calls."""

    def __init__(
        self,
        settings_store: IToolSettingsStore,
        counter: IToolCallCounter | None,
        *,
        defaults: ToolRateLimitDefaults | None = None,
        cache_ttl_s: float = DEFAULT_CACHE_TTL_SECONDS,
        counter_timeout_s: float = DEFAULT_COUNTER_TIMEOUT_SECONDS,
        settings_timeout_s: float = DEFAULT_SETTINGS_TIMEOUT_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        """Create the enforcer.

        Args:
            settings_store: Source of the platform tool controls.
            counter: Shared counter for the rate limit; ``None`` disables rate
                limiting.
            defaults: The per-scope ceilings in force where none is stored; used
                only when the store has never been readable.
            cache_ttl_s: How long a read of the settings is reused.
            counter_timeout_s: Deadline for charging all of a call's counters;
                past it the call is allowed.
            settings_timeout_s: Deadline for one read of the settings; past it
                the last known settings (or the defaults) stay in force.
            monotonic: Clock for cache expiry (injected for tests).
            wall_clock: Clock for the rate window (injected for tests).
        """
        self._store = settings_store
        self._counter = counter
        self._defaults = defaults or ToolRateLimitDefaults()
        self._cache_ttl_s = cache_ttl_s
        self._counter_timeout_s = counter_timeout_s
        self._settings_timeout_s = settings_timeout_s
        self._counter_failure_logged_at: float | None = None
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._cached: ToolControlSettings | None = None
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()

    async def settings(self) -> ToolControlSettings:
        """The effective settings: cached, refreshed after the TTL.

        The read runs under ``settings_timeout_s`` while holding the lock every
        caller queues on, so a stalled query would otherwise stop every tool call
        on the worker until the invoker's own timeout refused it. The pool sets no
        ``command_timeout``, so nothing else bounds the query.
        """
        now = self._monotonic()
        if self._cached is not None and now - self._fetched_at < self._cache_ttl_s:
            return self._cached
        async with self._lock:
            now = self._monotonic()
            if self._cached is not None and now - self._fetched_at < self._cache_ttl_s:
                return self._cached
            try:
                self._cached = await asyncio.wait_for(
                    self._store.get(), timeout=self._settings_timeout_s
                )
            except Exception:
                logger.exception("Failed to read tool controls; keeping last known")
                if self._cached is None:
                    self._cached = ToolControlSettings(
                        rate_limit_defaults=self._defaults
                    )
            self._fetched_at = now
            return self._cached

    async def check_rate(self, principal_id: str | None, qualified_name: str) -> None:
        """Count one call against every allowance that covers it.

        The tool's own limit, its server's, and the principal's global ceiling are
        charged most specific first, and the first one exhausted refuses the call
        — so a call refused by a narrow limit does not also spend the broad one.

        Fails open. A counter that errors, or does not answer within
        ``counter_timeout_s`` for the whole charge, lets the call through: a Valkey
        blip must not stop every tool, and the per-execution budgets still apply.
        The deadline matters because ``ValkeyClient`` retries a timed-out command
        for far longer than the invoker waits, so without it the invoker's own
        timeout would expire first and the call would be refused after all.

        Args:
            principal_id: Whose allowance to charge; ``None`` is not limited.
            qualified_name: The tool being called, ``server-id_ToolName``.

        Raises:
            ToolRateLimitedError: If any covering allowance is exhausted.
        """
        if self._counter is None or not principal_id:
            return
        settings = await self.settings()
        try:
            await asyncio.wait_for(
                self._charge(principal_id, qualified_name, settings),
                timeout=self._counter_timeout_s,
            )
        except ToolRateLimitedError:
            raise
        except Exception:
            self._log_counter_failure()

    async def _charge(
        self, principal_id: str, qualified_name: str, settings: ToolControlSettings
    ) -> None:
        """Increment each covering counter, raising on the first one exhausted."""
        assert self._counter is not None
        now = self._wall_clock()
        window = int(now // RATE_WINDOW_SECONDS)
        for key_part, limit, scope in self._allowances(settings, qualified_name):
            count = await self._counter.increment(
                f"toolrate:{principal_id}:{key_part}:{window}",
                ttl_seconds=RATE_WINDOW_SECONDS * 2,
            )
            if count > limit:
                retry_after = max(1, int((window + 1) * RATE_WINDOW_SECONDS - now) + 1)
                raise ToolRateLimitedError(limit, retry_after, scope)

    def _log_counter_failure(self) -> None:
        """Log a counter outage at most once per cache TTL.

        An outage affects every tool call, so an unthrottled traceback per call
        would bury the log; ``settings()`` throttles its own failure the same way.
        """
        now = self._monotonic()
        last = self._counter_failure_logged_at
        if last is not None and now - last < self._cache_ttl_s:
            return
        self._counter_failure_logged_at = now
        logger.exception("Tool-call counter unavailable; allowing the calls")

    @staticmethod
    def _allowances(
        settings: ToolControlSettings, qualified_name: str
    ) -> list[tuple[str, int, str]]:
        """The (counter key part, ceiling, description) covering a call.

        Most specific first. A tool and its server always carry a ceiling — the
        stored one, else the default — so every call is charged to all three.
        """
        allowances = [
            (
                f"tool:{qualified_name}",
                settings.tool_limit(qualified_name),
                f"tool '{qualified_name}'",
            )
        ]
        try:
            server_id, _ = decode_qualified_name(qualified_name)
        except ValueError:
            server_id = None
        if server_id:
            allowances.append((
                f"server:{server_id}",
                settings.server_limit(server_id),
                f"server '{server_id}'",
            ))
        allowances.append(("all", settings.rate_limit.calls_per_minute, "this user"))
        return allowances


__all__ = ["ToolPolicyEnforcer"]

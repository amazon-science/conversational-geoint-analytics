"""Scheduler process entry point for the script scheduler.

Runs as a K8s CronJob every 60 seconds. Evaluates cron schedules
on all enabled scripts and submits due ones to the Valkey job stream.

Uses AsyncExitStack LIFO pattern for proper resource cleanup.
"""

import asyncio
import sys
from contextlib import AsyncExitStack

from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)
from fangorn.entmoot.scheduler import SchedulerConfig, SchedulerService
from fangorn.heartwood.db import build_pool
from fangorn.heartwood.logging import logger
from fangorn.heartwood.observability import (
    configure_tracing,
    instrument_http_clients,
    shutdown_tracing,
)


async def run_scheduler() -> list[str]:
    """Initialize resources, run one tick, and return the tick's errors."""
    config = SchedulerConfig()

    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name="entmoot-scheduler"))

        # REQUIRED, and checked BEFORE any resource is constructed. There is no
        # HTTP fallback (xylem does not serve /scripts/scheduled any more), so
        # without a DSN this process can only ever fire nothing — and tick()'s
        # broad handler would turn that into a logged error and a clean exit,
        # leaving the CronJob reporting Completed every minute forever while no
        # scheduled script runs. A missing credential has to look like a broken
        # deployment, not a quiet one.
        dsn = config.postgres_dsn.get_secret_value()
        if not dsn:
            raise RuntimeError(
                "ENTMOOT_SCHEDULER_POSTGRES_DSN is not set. Scheduled-script "
                "discovery reads entmoot's schema directly and has no HTTP "
                "fallback, so the scheduler cannot run without it."
            )

        valkey = ValkeyClient(
            url=config.valkey_url,
            prefix=config.valkey_prefix,
        )
        await valkey.initialize()
        stack.push_async_callback(valkey.close)

        # Read scheduled scripts from entmoot's own schema: one indexed query
        # over the schedule_enabled partial index instead of a paged HTTP walk
        # against xylem on every 60s tick. One tick needs one connection; the
        # cap of 2 is the process's whole budget.
        #
        # Uses the DSN validated at the top of this function.
        pool = await build_pool(
            dsn,
            search_path="entmoot",
            min_size=1,
            max_size=2,
            iam_auth=config.db_iam_auth,
            region=config.db_region,
            application_name="entmoot-scheduler",
        )
        stack.push_async_callback(pool.close)
        script_store = PostgresScriptStore(pool=pool)

        scheduler = SchedulerService(config, valkey, script_store=script_store)
        result = await scheduler.tick()
        logger.info(
            f"Scheduler tick complete: "
            f"{result.scripts_submitted} submitted, "
            f"{result.scripts_skipped} skipped, "
            f"{result.scripts_queried} queried"
        )
        if result.errors:
            logger.warning(
                f"Scheduler tick had {len(result.errors)} error(s): {result.errors}"
            )
        return list(result.errors)

    return []


def main() -> None:
    """Entry point for the scheduler process."""
    configure_tracing()
    instrument_http_clients()

    logger.info("Starting entmoot-scheduler")

    try:
        errors = asyncio.run(run_scheduler())
    except KeyboardInterrupt:
        return

    # Exit non-zero when the tick recorded errors, so a persistently failing
    # scheduler shows up as a failing Job instead of a Completed one. Without this
    # every failure mode — no DB credential, an unreachable store, a bad query —
    # renders identically to "nothing was due".
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()

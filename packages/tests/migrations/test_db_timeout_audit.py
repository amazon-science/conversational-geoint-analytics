"""The command-timeout audit script runs against the schema that ships.

``packages/tests/loadtest/db_timeout_audit.py`` reproduces the numbers in
``docs/investigations/db-command-timeout-audit.md`` by seeding volume and driving
the real store methods. It is only useful while it still runs: a store method
renamed, a column the seed writes dropped by a migration, or a statement the
query logger stops attributing would quietly make the next re-measurement
impossible. So it runs here, at a hundredth of the audit volume, over a
dbmate-managed database — every case must execute without error and be
attributed the statements its store method actually sends.
"""

from __future__ import annotations

import asyncpg
import pytest

from packages.tests.loadtest.db_timeout_audit import (
    HOT_WS,
    SITES,
    AuditCase,
    Measurement,
    Volumes,
    measure,
    open_stores,
    run_audit,
    seed,
)
from packages.tests.migrations.dbmate_harness import managed_db

#: The schema as it ships: every migration applied.
database = managed_db(migrated=True)

SMALL = Volumes().scaled(0.01)


def _quiet(_: str) -> None:
    return None


class TestVerdict:
    @pytest.mark.parametrize(
        ("worst_ms", "verdict"),
        [(5.0, "ok"), (999.9, "ok"), (1000.0, "watch"), (10_000.0, "exceeds")],
    )
    def test_bands_against_the_default_command_timeout(
        self, worst_ms: float, verdict: str
    ) -> None:
        m = Measurement(file="f", function="g", case="c", worst_statement_ms=worst_ms)
        assert m.verdict == verdict

    def test_an_error_is_never_reported_as_within_budget(self) -> None:
        m = Measurement(file="f", function="g", case="c", error="boom")
        assert m.verdict == "error"


class TestAuditRun:
    async def test_every_case_runs_and_is_measured(self, database: str) -> None:
        report = await run_audit(database, volumes=SMALL, repeats=1, log=_quiet)

        errors = {
            f"{m.function}: {m.case}": m.error for m in report.measurements if m.error
        }
        assert not errors
        assert [(m.file, m.function, m.case) for m in report.measurements] == [
            (c.file, c.function, c.case) for c in SITES
        ]
        unmeasured = [m.case for m in report.measurements if m.statements == 0]
        assert not unmeasured, (
            f"cases whose SQL the query logger never saw: {unmeasured}"
        )

    async def test_driver_traffic_is_not_attributed_to_the_store(
        self, database: str
    ) -> None:
        # count_datasets sends exactly one statement. The pool's release reset
        # and the jsonb codec's type introspection also pass through the query
        # logger; counted, they would inflate (or become) a case's worst time.
        report = await run_audit(database, volumes=SMALL, repeats=1, log=_quiet)
        counts = [m for m in report.measurements if m.function == "count_datasets"]
        assert counts
        assert all(m.statements == 1 for m in counts)
        assert all("count(*)" in (m.worst_query or "") for m in counts)

    async def test_a_statement_past_the_cap_is_cancelled_and_reported(
        self, database: str
    ) -> None:
        # The audit must survive the very queries it exists to find: one that
        # would run for minutes is cancelled at the cap and reported as over
        # budget, not waited on and not mistaken for an error.
        await seed(database, SMALL, log=_quiet)
        stores, pools = await open_stores(database, SMALL, statement_cap_s=0.2)
        sleeper = AuditCase(
            file="f",
            function="g",
            case="sleeps past the cap",
            run=lambda s: s.metadata.pool.fetch("SELECT pg_sleep(5)"),
        )
        try:
            m = await measure(stores, sleeper, repeats=3, statement_cap_s=0.2)
        finally:
            for pool in pools:
                await pool.close()
        assert m.timed_out
        assert m.verdict == "exceeds"
        assert m.error is None
        assert m.call_ms < 2000
        assert m.worst_query == "SELECT pg_sleep(5)"

    async def test_seed_reaches_the_requested_volumes(self, database: str) -> None:
        await seed(database, SMALL, log=_quiet)
        conn = await asyncpg.connect(database)
        try:
            hot = await conn.fetchval(
                "SELECT count(*) FROM xylem.dataset_metadata WHERE workspace_id = $1",
                HOT_WS,
            )
            invocations = await conn.fetchval(
                "SELECT count(*) FROM xylem.tool_invocations"
            )
            tools = await conn.fetchval("SELECT count(*) FROM xylem.mcp_tools")
            messages = await conn.fetchval("SELECT count(*) FROM entmoot.messages")
        finally:
            await conn.close()
        assert hot == SMALL.hot_datasets
        assert invocations == SMALL.invocations
        assert tools == SMALL.tools
        assert messages == SMALL.messages

    async def test_refuses_to_seed_a_database_that_has_data(
        self, database: str
    ) -> None:
        await seed(database, SMALL, log=_quiet)
        with pytest.raises(SystemExit, match="refusing to seed"):
            await seed(database, SMALL, log=_quiet)

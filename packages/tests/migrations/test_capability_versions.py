"""Capability versions, against a real PostgreSQL.

`20261110000001_capability_versions.sql` adds an append-only version table,
makes every existing capability its own v1 and points the capability at it.
Which writes are refused is the trigger's and the constraints' behaviour, so
the shipped up and down bodies run verbatim over the real managed schema one
version short of it (``dbmate_harness``), seeded with two capabilities.
`20261116000001_capability_candidates.sql` and
`20261117000001_capability_evaluations.sql`, which build on it, are tested here
too: their bodies run verbatim on top, in order.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migration_section,
    version_before,
)

#: The migration under test, and the ones that build on it.
VERSION = "20261110000001"
CANDIDATES = "20261116000001"
EVALUATIONS = "20261117000001"
GLOBAL_NAME = "20261117000002"
PUBLICATION = "20261120000001"
VERSION_RECORD = "20261120000002"
ROLLBACK = "20261123000001"
REGISTERED = datetime(2026, 1, 1, tzinfo=UTC)

# The columns a version copies from the capability it was registered as.
CONTENT = (
    "endpoint_name",
    "model_name",
    "model_ref",
    "description",
    "instructions",
    "input_schema",
    "output_schema",
    "dataset_ids",
    "kind",
    "sample_input",
    "eval_metrics",
)

database = managed_db(up_to=version_before(VERSION))


def _section(name: str, version: str = VERSION) -> str:
    return migration_section(version, name)


@pytest.fixture
async def conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    """The managed capabilities table, one version short, holding two capabilities."""
    connection = await asyncpg.connect(database)
    try:
        await connection.executemany(
            """INSERT INTO capabilities.capabilities (
                   workspace_id, name, endpoint_name, model_name, eval_metrics,
                   updated_at
               ) VALUES ('ws', $1, $2, 'm', '{"accuracy": 0.9}', $3)""",
            [("weather", "ep-w", REGISTERED), ("traffic", "ep-t", REGISTERED)],
        )
        yield connection
    finally:
        await connection.close()


async def _capability_id(conn: asyncpg.Connection, name: str) -> UUID:
    return await conn.fetchval(
        "SELECT id FROM capabilities.capabilities WHERE name = $1", name
    )


async def _versions(conn: asyncpg.Connection) -> list[asyncpg.Record]:
    return await conn.fetch(
        "SELECT * FROM capabilities.capability_versions ORDER BY version"
    )


async def _add_version(
    conn: asyncpg.Connection, name: str, version: int, state: str
) -> asyncpg.Record:
    return await conn.fetchrow(
        """INSERT INTO capabilities.capability_versions
               (capability_id, version, state, endpoint_name, model_name)
           VALUES ($1, $2, $3, 'ep-new', 'm')
           RETURNING *""",
        await _capability_id(conn, name),
        version,
        state,
    )


async def _move(
    conn: asyncpg.Connection, version_id: UUID, state: str
) -> asyncpg.Record:
    return await conn.fetchrow(
        """UPDATE capabilities.capability_versions SET state = $2
           WHERE id = $1 RETURNING *""",
        version_id,
        state,
    )


async def _weather_v1(conn: asyncpg.Connection) -> UUID:
    return await conn.fetchval(
        """SELECT active_version_id FROM capabilities.capabilities
           WHERE name = 'weather'"""
    )


async def _version_in(conn: asyncpg.Connection, state: str) -> UUID:
    """A version of weather in ``state``, reached by allowed moves."""
    if state == "active":
        return await _weather_v1(conn)
    if state == "retired":
        v1 = await _weather_v1(conn)
        await _move(conn, v1, "retired")
        return v1
    candidate = await _add_version(conn, "weather", 2, "candidate")
    if state == "failed":
        await _move(conn, candidate["id"], "failed")
    return candidate["id"]


class TestBackfill:
    async def test_up_makes_every_capability_its_own_active_v1(self, conn):
        await conn.execute(_section("up"))

        capabilities = {
            r["id"]: r
            for r in await conn.fetch("SELECT * FROM capabilities.capabilities")
        }
        versions = await _versions(conn)
        assert len(versions) == len(capabilities) == 2
        for version in versions:
            capability = capabilities[version["capability_id"]]
            assert capability["active_version_id"] == version["id"]
            assert (version["version"], version["state"], version["backfilled"]) == (
                1,
                "active",
                True,
            )
            assert {c: version[c] for c in CONTENT} == {
                c: capability[c] for c in CONTENT
            }
            assert version["created_at"] == version["activated_at"] == REGISTERED
            assert capability["updated_at"] == REGISTERED

    async def test_running_up_twice_is_harmless(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up"))

        assert [v["version"] for v in await _versions(conn)] == [1, 1]


class TestVersionsAreAppendOnly:
    @pytest.mark.parametrize(
        "assignment",
        [
            "endpoint_name = 'ep-other'",
            """eval_metrics = '{"accuracy": 1.0}'""",
            "version = 2",
            "backfilled = FALSE",
        ],
    )
    async def test_a_version_never_changes_even_as_it_moves(self, conn, assignment):
        await conn.execute(_section("up"))

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE capabilities.capability_versions"
                f" SET state = 'retired', {assignment} WHERE id = $1",
                await _weather_v1(conn),
            )

    async def test_a_retrain_retires_v1_and_activates_v2(self, conn):
        await conn.execute(_section("up"))
        v1 = await _weather_v1(conn)
        v2 = await _add_version(conn, "weather", 2, "candidate")
        assert v2["activated_at"] is None

        retired = await _move(conn, v1, "retired")
        activated = await _move(conn, v2["id"], "active")

        assert retired["retired_at"] is not None
        assert retired["activated_at"] == REGISTERED
        assert activated["activated_at"] is not None
        assert activated["retired_at"] is None

    async def test_a_candidate_can_fail(self, conn):
        await conn.execute(_section("up"))
        candidate = await _add_version(conn, "weather", 2, "candidate")

        failed = await _move(conn, candidate["id"], "failed")

        assert (failed["state"], failed["activated_at"]) == ("failed", None)

    @pytest.mark.parametrize(
        "before, after",
        [
            ("active", "active"),
            ("active", "candidate"),
            ("active", "failed"),
            ("candidate", "retired"),
            ("failed", "active"),
            ("retired", "active"),
        ],
    )
    async def test_no_other_move_is_allowed(self, conn, before, after):
        await conn.execute(_section("up"))
        version_id = await _version_in(conn, before)

        with pytest.raises(asyncpg.CheckViolationError):
            await _move(conn, version_id, after)

    @pytest.mark.parametrize("state", ["failed", "retired"])
    async def test_a_version_starts_as_candidate_or_active(self, conn, state):
        await conn.execute(_section("up"))

        with pytest.raises(asyncpg.CheckViolationError):
            await _add_version(conn, "weather", 2, state)


class TestActiveVersion:
    async def test_a_capability_has_one_active_version(self, conn):
        await conn.execute(_section("up"))

        with pytest.raises(asyncpg.UniqueViolationError):
            await _add_version(conn, "weather", 2, "active")

    async def test_a_capability_points_only_at_its_own_versions(self, conn):
        await conn.execute(_section("up"))

        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                """UPDATE capabilities.capabilities SET active_version_id = (
                       SELECT active_version_id FROM capabilities.capabilities
                       WHERE name = 'traffic'
                   ) WHERE name = 'weather'"""
            )

    async def test_a_capability_without_a_version_is_accepted(self, conn):
        await conn.execute(_section("up"))

        await conn.execute(
            """INSERT INTO capabilities.capabilities
                   (workspace_id, name, endpoint_name, model_name)
               VALUES ('ws', 'from_an_old_pod', 'ep-o', 'm')"""
        )

        assert (
            await conn.fetchval(
                """SELECT active_version_id FROM capabilities.capabilities
               WHERE name = 'from_an_old_pod'"""
            )
            is None
        )

    async def test_deleting_a_capability_deletes_its_versions(self, conn):
        await conn.execute(_section("up"))
        await _add_version(conn, "weather", 2, "candidate")
        traffic = await _capability_id(conn, "traffic")

        await conn.execute(
            "DELETE FROM capabilities.capabilities WHERE name = 'weather'"
        )

        assert [v["capability_id"] for v in await _versions(conn)] == [traffic]


class TestDown:
    async def test_down_keeps_the_capabilities_and_drops_their_history(self, conn):
        await conn.execute(_section("up"))

        await conn.execute(_section("down"))

        assert (
            await conn.fetchval(
                "SELECT to_regclass('capabilities.capability_versions')"
            )
            is None
        )
        assert (
            await conn.fetchval(
                "SELECT to_regprocedure('capabilities.capability_versions_guard()')"
            )
            is None
        )
        rows = await conn.fetch("SELECT * FROM capabilities.capabilities ORDER BY name")
        assert [(r["name"], r["endpoint_name"]) for r in rows] == [
            ("traffic", "ep-t"),
            ("weather", "ep-w"),
        ]
        assert "active_version_id" not in rows[0].keys()


async def _versioned_with_a_late_row(conn: asyncpg.Connection) -> None:
    """Versions migrated, then ``late`` written by an older pod, with no version."""
    await conn.execute(_section("up"))
    await conn.execute(
        """INSERT INTO capabilities.capabilities
               (workspace_id, name, endpoint_name, model_name, updated_at)
           VALUES ('ws', 'late', 'ep-l', 'm', $1)""",
        REGISTERED,
    )


class TestCandidatesMigration:
    async def test_up_versions_the_late_row_and_adds_the_hash(self, conn):
        await _versioned_with_a_late_row(conn)
        before = {v["id"] for v in await _versions(conn)}

        await conn.execute(_section("up", CANDIDATES))

        late = await conn.fetchrow(
            "SELECT * FROM capabilities.capabilities WHERE name = 'late'"
        )
        (v1,) = [v for v in await _versions(conn) if v["id"] not in before]
        assert (late["active_version_id"], late["updated_at"]) == (
            v1["id"],
            REGISTERED,
        )
        assert (v1["version"], v1["state"], v1["backfilled"], v1["schema_hash"]) == (
            1,
            "active",
            True,
            None,
        )
        candidate = await conn.fetchrow(
            """INSERT INTO capabilities.capability_versions
                   (capability_id, version, state, endpoint_name, model_name,
                    schema_hash)
               VALUES ($1, 2, 'candidate', 'ep-c', 'm', $2) RETURNING *""",
            await _capability_id(conn, "weather"),
            "a" * 64,
        )
        assert candidate["schema_hash"] == "a" * 64
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET state = 'failed', schema_hash = $2 WHERE id = $1""",
                candidate["id"],
                "b" * 64,
            )
        assert await conn.fetchval(
            "SELECT to_regclass("
            "'capabilities.idx_capability_versions_candidate_endpoints')"
        )

    async def test_down_deletes_unpublished_rows_and_drops_the_hash(self, conn):
        """An older server would serve them; it reads every row as published."""
        await _versioned_with_a_late_row(conn)
        await conn.execute(_section("up", CANDIDATES))
        await conn.execute(
            """INSERT INTO capabilities.capabilities
                   (workspace_id, name, endpoint_name, model_name)
               VALUES ('ws', 'pending', 'ep-p', 'm')"""
        )
        await _add_version(conn, "pending", 1, "candidate")
        await _add_version(conn, "weather", 2, "candidate")

        await conn.execute(_section("down", CANDIDATES))

        rows = await conn.fetch(
            "SELECT name FROM capabilities.capabilities ORDER BY name"
        )
        assert [r["name"] for r in rows] == ["late", "traffic", "weather"]
        versions = await _versions(conn)
        assert sorted(v["state"] for v in versions) == [
            "active",
            "active",
            "active",
            "candidate",
        ]
        assert "schema_hash" not in versions[0].keys()
        assert not await conn.fetchval(
            "SELECT to_regclass("
            "'capabilities.idx_capability_versions_candidate_endpoints')"
        )


class TestEvaluationsMigration:
    async def test_a_candidate_evaluation_is_written_once(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up", CANDIDATES))
        candidate = await _add_version(conn, "weather", 2, "candidate")
        await conn.execute(_section("up", EVALUATIONS))

        recorded = await conn.fetchrow(
            """UPDATE capabilities.capability_versions
               SET evaluation = $2::jsonb WHERE id = $1 RETURNING *""",
            candidate["id"],
            (
                '{"endpoint_name":"ep-c","holdout_location":"s3://bucket/xylem/'
                'ws/roots-mlops-training/holdouts/job.parquet","target":"weather",'
                '"primary_metric":"accuracy","metric_value":0.9,'
                '"baseline_value":0.3,"rows":10}'
            ),
        )
        assert json.loads(recorded["evaluation"])["metric_value"] == 0.9
        assert recorded["evaluated_at"] is not None

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET evaluation = '{"metric_value": 1.0}'::jsonb WHERE id = $1""",
                candidate["id"],
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET evaluation = '{"metric_value": 1.0}'::jsonb
                   WHERE id = $1""",
                await _weather_v1(conn),
            )

    async def test_down_removes_evaluation_fields_and_restores_the_guard(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up", CANDIDATES))
        await conn.execute(_section("up", EVALUATIONS))
        candidate = await _add_version(conn, "weather", 2, "candidate")

        await conn.execute(_section("down", EVALUATIONS))
        row = await conn.fetchrow(
            "SELECT * FROM capabilities.capability_versions WHERE id = $1",
            candidate["id"],
        )
        assert "evaluation" not in row.keys()
        assert "evaluated_at" not in row.keys()
        assert (await _move(conn, candidate["id"], "failed"))["state"] == "failed"


class TestGlobalNameMigration:
    async def test_canonical_name_is_owned_by_one_workspace(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up", CANDIDATES))
        await conn.execute(_section("up", GLOBAL_NAME))
        await conn.execute(
            """INSERT INTO capabilities.capabilities
                   (workspace_id, name, endpoint_name, model_name)
               VALUES ('ws-other', 'storm-forecast', 'ep-a', 'm')"""
        )

        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """INSERT INTO capabilities.capabilities
                       (workspace_id, name, endpoint_name, model_name)
                   VALUES ('ws-third', 'storm_forecast', 'ep-b', 'm')"""
            )

        await conn.execute(_section("down", GLOBAL_NAME))
        await conn.execute(
            """INSERT INTO capabilities.capabilities
                   (workspace_id, name, endpoint_name, model_name)
               VALUES ('ws-third', 'storm_forecast', 'ep-b', 'm')"""
        )

    async def test_names_that_already_collide_are_renamed_oldest_first(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up", CANDIDATES))
        long_name = "a" * 22 + "-" + "b" * 22
        await conn.executemany(
            """INSERT INTO capabilities.capabilities
                   (workspace_id, name, endpoint_name, model_name, created_at)
               VALUES ($1, $2, $3, 'm', $4)""",
            [
                ("ws-new", "storm_forecast", "ep-new", REGISTERED.replace(month=2)),
                ("ws-old", "storm-forecast", "ep-old", REGISTERED),
                ("ws-old", long_name, "ep-long-a", REGISTERED),
                (
                    "ws-new",
                    long_name.replace("-", "_"),
                    "ep-long-b",
                    REGISTERED.replace(month=2),
                ),
            ],
        )

        await conn.execute(_section("up", GLOBAL_NAME))

        names = dict(
            await conn.fetch(
                "SELECT endpoint_name, name FROM capabilities.capabilities"
                " WHERE endpoint_name LIKE 'ep-%'"
            )
        )
        assert names["ep-old"] == "storm-forecast"
        assert re.fullmatch(r"storm_forecast_[0-9a-f]{6}", names["ep-new"])
        assert names["ep-long-a"] == long_name
        assert re.fullmatch(r"a{22}_b{15}_[0-9a-f]{6}", names["ep-long-b"])
        assert len(names["ep-long-b"]) == 45


async def _published_schema(conn: asyncpg.Connection) -> None:
    for migration in (VERSION, CANDIDATES, EVALUATIONS, PUBLICATION):
        await conn.execute(_section("up", migration))


async def _candidate_on(
    conn: asyncpg.Connection, name: str, version: int, base: UUID | None
) -> asyncpg.Record:
    return await conn.fetchrow(
        """INSERT INTO capabilities.capability_versions
               (capability_id, version, state, endpoint_name, model_name,
                base_active_version_id)
           VALUES ($1, $2, 'candidate', 'ep-c', 'm', $3) RETURNING *""",
        await _capability_id(conn, name),
        version,
        base,
    )


class TestPublicationMigration:
    async def test_a_candidates_base_is_its_own_capabilitys_and_never_changes(
        self, conn
    ):
        await _published_schema(conn)
        weather_v1 = await _weather_v1(conn)
        candidate = await _candidate_on(conn, "weather", 2, weather_v1)
        assert candidate["base_active_version_id"] == weather_v1

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET base_active_version_id = NULL WHERE id = $1""",
                candidate["id"],
            )
        traffic_v1 = await conn.fetchval(
            """SELECT active_version_id FROM capabilities.capabilities
               WHERE name = 'traffic'"""
        )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await _candidate_on(conn, "weather", 3, traffic_v1)

    async def test_down_drops_the_base_and_keeps_the_versions(self, conn):
        await _published_schema(conn)
        candidate = await _candidate_on(conn, "weather", 2, await _weather_v1(conn))

        await conn.execute(_section("down", PUBLICATION))

        row = await conn.fetchrow(
            "SELECT * FROM capabilities.capability_versions WHERE id = $1",
            candidate["id"],
        )
        assert "base_active_version_id" not in row.keys()
        assert not await conn.fetchval(
            "SELECT to_regclass('capabilities.idx_capability_versions_retired_at')"
        )
        assert (await _move(conn, candidate["id"], "failed"))["state"] == "failed"


class TestVersionRecordMigration:
    async def test_provenance_is_written_once_and_the_publisher_on_publication(
        self, conn
    ):
        await _published_schema(conn)
        await conn.execute(_section("up", VERSION_RECORD))
        candidate = await conn.fetchrow(
            """INSERT INTO capabilities.capability_versions
                   (capability_id, version, state, endpoint_name, model_name,
                    provenance)
               VALUES ($1, 2, 'candidate', 'ep-c', 'm', '{"release": "abc"}')
               RETURNING *""",
            await _capability_id(conn, "weather"),
        )

        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET provenance = '{"release": "forged"}' WHERE id = $1""",
                candidate["id"],
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET published_by = 'user-1' WHERE id = $1""",
                candidate["id"],
            )
        await _move(conn, await _weather_v1(conn), "retired")
        published = await conn.fetchrow(
            """UPDATE capabilities.capability_versions
               SET state = 'active', published_by = 'user-1' WHERE id = $1
               RETURNING *""",
            candidate["id"],
        )
        assert published["published_by"] == "user-1"
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET state = 'retired', published_by = 'user-2' WHERE id = $1""",
                candidate["id"],
            )

    async def test_down_drops_the_record_and_keeps_the_guard(self, conn):
        await _published_schema(conn)
        await conn.execute(_section("up", VERSION_RECORD))

        await conn.execute(_section("down", VERSION_RECORD))

        row = await conn.fetchrow(
            "SELECT * FROM capabilities.capability_versions WHERE id = $1",
            await _weather_v1(conn),
        )
        assert "provenance" not in row.keys()
        assert "published_by" not in row.keys()
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET endpoint_name = 'ep-other' WHERE id = $1""",
                await _weather_v1(conn),
            )


async def _rollback_schema(conn: asyncpg.Connection) -> None:
    await _published_schema(conn)
    for migration in (VERSION_RECORD, ROLLBACK):
        await conn.execute(_section("up", migration))


async def _rollback_of(
    conn: asyncpg.Connection, name: str, target: UUID | None, reason: str | None
) -> asyncpg.Record:
    return await conn.fetchrow(
        """INSERT INTO capabilities.capability_versions
               (capability_id, version, state, endpoint_name, model_name,
                rolled_back_from, rollback_reason)
           VALUES ($1, 2, 'candidate', 'ep-r', 'm', $2, $3) RETURNING *""",
        await _capability_id(conn, name),
        target,
        reason,
    )


class TestRollbackMigration:
    async def test_a_rollback_is_written_once_with_the_version(self, conn):
        await _rollback_schema(conn)
        v1 = await _weather_v1(conn)
        rollback = await _rollback_of(conn, "weather", v1, "v2 misclassifies storms")

        assert (rollback["rolled_back_from"], rollback["rollback_reason"]) == (
            v1,
            "v2 misclassifies storms",
        )
        for column, value in (
            ("rolled_back_from", None),
            ("rollback_reason", "forged"),
        ):
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    f"""UPDATE capabilities.capability_versions
                        SET {column} = $2 WHERE id = $1""",
                    rollback["id"],
                    value,
                )
        # Its state still moves.
        assert (await _move(conn, rollback["id"], "failed"))["state"] == "failed"

    async def test_it_restores_a_version_of_the_same_capability(self, conn):
        await _rollback_schema(conn)
        traffic_v1 = await conn.fetchval(
            """SELECT active_version_id FROM capabilities.capabilities
               WHERE name = 'traffic'"""
        )

        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await _rollback_of(conn, "weather", traffic_v1, "restore")

    @pytest.mark.parametrize(
        ("has_target", "reason"),
        [(True, None), (True, "  "), (False, "restore")],
        ids=["no-reason", "blank-reason", "no-version"],
    )
    async def test_it_needs_both_the_version_and_a_reason(
        self, conn, has_target, reason
    ):
        await _rollback_schema(conn)
        target = await _weather_v1(conn) if has_target else None

        with pytest.raises(asyncpg.CheckViolationError):
            await _rollback_of(conn, "weather", target, reason)

    async def test_down_drops_the_rollback_and_keeps_the_guard(self, conn):
        await _rollback_schema(conn)

        await conn.execute(_section("down", ROLLBACK))

        row = await conn.fetchrow(
            "SELECT * FROM capabilities.capability_versions WHERE id = $1",
            await _weather_v1(conn),
        )
        assert "rolled_back_from" not in row.keys()
        assert "rollback_reason" not in row.keys()
        assert "provenance" in row.keys()
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                """UPDATE capabilities.capability_versions
                   SET endpoint_name = 'ep-other' WHERE id = $1""",
                await _weather_v1(conn),
            )

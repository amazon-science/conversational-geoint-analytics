"""jsonb binding and versioned upsert for :class:`CapabilitiesStore`.

The pool registers ``fangorn.heartwood.db.register_jsonb_codec``, so the store binds the
schema/sample/metrics/smoke-test columns as Python values and reads them back
decoded. A pre-dumped string would be encoded again by the codec and land as a
jsonb *string scalar* — the capability's tool schema would then fail to load.

The upsert's compare-and-swap and version bookkeeping are pinned here only as
SQL text, binds, statement order and transaction use. Known gaps, which only a
database decides: that ``ON CONFLICT ... DO UPDATE ... WHERE`` leaves a row
whose endpoint or active version moved untouched and returns no row, that
``endpoint_name = NULL`` matches nothing so a caller that read no row never
overwrites one, which of two racing retrains wins, the ``MAX(version) + 1``
numbering, the at-most-one-active-version constraint and the trigger refusing
any version change but a state move. The migration's backfill is covered by
``packages/tests/migrations/test_capability_versions.py``.

The endpoint reaper's read of every endpoint in use is pinned as unscoped SQL;
that ``UNION`` collapses an endpoint two capabilities share is the database's.
Candidate numbering, the one-evaluation-per-candidate CHECK and the
``FOR UPDATE`` that serializes concurrent evaluators are the database's too, as
are the global canonical-name index deciding a registration race and a name
becoming free once its owner deletes it, and the ``NOW() - interval`` windows
the reaper's drain reads select.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models.dimensions.capability import CapabilityInfo
from fangorn.roots.mlops.capabilities.store import CapabilitiesStore

INPUT_SCHEMA = {"type": "object", "properties": {"x": {"type": "number"}}}
OUTPUT_SCHEMA = {"type": "object", "properties": {"y": {"type": "number"}}}


def _row() -> dict:
    now = datetime.now(UTC)
    return {
        "id": "cap-1",
        "workspace_id": "ws-1",
        "name": "score",
        "endpoint_name": "ep",
        "model_name": "m",
        "model_ref": None,
        "description": "",
        "instructions": "",
        "input_schema": INPUT_SCHEMA,
        "output_schema": OUTPUT_SCHEMA,
        "dataset_ids": ["ds-1"],
        "kind": "tabular",
        "sample_input": {"x": 1},
        "eval_metrics": {"rmse": 1},
        "created_at": now,
        "updated_at": now,
        "active_version_id": "ver-1",
        "version": 1,
    }


def _version_row() -> dict:
    now = datetime.now(UTC)
    row = _row()
    for key in ("id", "workspace_id", "name", "updated_at", "active_version_id"):
        del row[key]
    return {
        **row,
        "id": "ver-1",
        "capability_id": "cap-1",
        "version": 1,
        "state": "active",
        "smoke_test": {"ok": True},
        "backfilled": False,
        "created_at": now,
        "activated_at": now,
        "retired_at": None,
        "schema_hash": None,
        "evaluation": None,
        "evaluated_at": None,
        "base_active_version_id": None,
    }


@pytest.fixture
def store_and_conn():
    conn = AsyncMock()
    conn.fetchrow.return_value = _row()
    conn.fetchval.side_effect = ["cap-1", "ver-2"]
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=transaction)
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=conn)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire.return_value = acquire
    store = CapabilitiesStore(dsn="postgresql://unused")
    store._pool = pool
    return store, conn


def _info(**overrides) -> CapabilityInfo:
    return CapabilityInfo(**{
        "name": "score",
        "endpoint_name": "ep",
        "model_name": "m",
        **overrides,
    })


def _insert_params(conn) -> list:
    _sql, *params = conn.fetchval.await_args_list[0].args
    return params


class TestUpsert:
    async def test_binds_jsonb_columns_as_python_values(self, store_and_conn):
        store, conn = store_and_conn

        await store.upsert(
            "ws-1",
            _info(
                input_schema=INPUT_SCHEMA,
                output_schema=OUTPUT_SCHEMA,
                dataset_ids=["ds-1"],
                sample_input={"x": 1},
                eval_metrics={"rmse": 1.0},
            ),
            expected=None,
            smoke_test={"ok": True},
        )

        params = _insert_params(conn)
        # $8 input_schema, $9 output_schema, $12 sample_input, $13 eval_metrics
        assert params[7] == INPUT_SCHEMA
        assert params[8] == OUTPUT_SCHEMA
        assert params[11] == {"x": 1}
        assert params[12] == {"rmse": 1.0}
        sql, *version_params = conn.fetchval.await_args_list[1].args
        assert "INSERT INTO capability_versions" in sql
        assert version_params[:2] == ["cap-1", {"ok": True}]
        # $3 is the interface hash a candidate is diffed against.
        assert len(version_params) == 3
        assert isinstance(version_params[2], str)

    async def test_absent_sample_metrics_and_smoke_bind_sql_null(self, store_and_conn):
        store, conn = store_and_conn

        await store.upsert("ws-1", _info(), expected=None, smoke_test=None)

        params = _insert_params(conn)
        assert params[11] is None
        assert params[12] is None
        assert conn.fetchval.await_args_list[1].args[2] is None

    async def test_retires_then_records_then_activates_in_one_transaction(
        self, store_and_conn
    ):
        store, conn = store_and_conn

        cap = await store.upsert("ws-1", _info(), expected=None, smoke_test=None)

        # The outer transaction, and the savepoint the capability insert runs in
        # so a taken name does not abort it.
        assert conn.transaction.call_count == 2
        retire, activate = conn.execute.await_args_list
        assert "SET state = 'retired'" in retire.args[0]
        assert "state = 'active'" in retire.args[0]
        assert retire.args[1:] == ("cap-1",)
        assert "SET active_version_id = $2 WHERE id = $1" in activate.args[0]
        assert activate.args[1:] == ("cap-1", "ver-2")
        final_sql, final_id = conn.fetchrow.await_args.args
        assert "LEFT JOIN capability_versions v" in final_sql
        assert final_id == "cap-1"
        assert cap is not None and cap.version == 1


class TestCompareAndSwap:
    async def test_update_is_conditioned_on_endpoint_and_active_version(
        self, store_and_conn
    ):
        store, conn = store_and_conn
        # The caller's read differs from the row, so the swap goes ahead.
        conn.fetchrow.side_effect = [_row(), _version_row(), _row()]
        expected = await _capability(store_and_conn, endpoint_name="ep-1")

        await store.upsert(
            "ws-1", _info(endpoint_name="ep-2"), expected=expected, smoke_test=None
        )

        sql, *params = conn.fetchval.await_args_list[0].args
        assert "ON CONFLICT (workspace_id, name) DO UPDATE SET" in sql
        assert "WHERE capabilities.endpoint_name = $14" in sql
        assert "active_version_id IS NOT DISTINCT FROM $15::uuid" in sql
        assert "RETURNING id" in sql
        assert len(params) == 15
        assert params[2] == "ep-2"
        assert params[13] == "ep-1"
        assert params[14] == "ver-1"

    async def test_no_row_read_binds_null_expectations(self, store_and_conn):
        store, conn = store_and_conn

        await store.upsert("ws-1", _info(), expected=None, smoke_test=None)

        params = _insert_params(conn)
        assert params[13] is None
        assert params[14] is None

    async def test_a_lost_swap_returns_none_and_records_no_version(
        self, store_and_conn
    ):
        store, conn = store_and_conn
        conn.fetchval.side_effect = [None]

        result = await store.upsert("ws-1", _info(), expected=None, smoke_test=None)

        assert result is None
        conn.execute.assert_not_awaited()

    async def test_reregistering_the_active_version_writes_nothing(
        self, store_and_conn
    ):
        store, conn = store_and_conn
        expected = await _capability(store_and_conn)
        conn.fetchrow.side_effect = [_row(), _version_row()]

        result = await store.upsert(
            "ws-1", expected.to_info(), expected=expected, smoke_test=None
        )

        # The current row comes back (fresh timestamps), not the caller's read.
        assert result is not None and result is not expected
        assert result.to_info() == expected.to_info()
        assert result.active_version_id == "ver-1"
        lock_sql, *lock_params = conn.fetchrow.await_args_list[0].args
        assert "FOR UPDATE OF c" in lock_sql
        assert lock_params == ["ws-1", "score"]
        conn.fetchval.assert_not_awaited()
        conn.execute.assert_not_awaited()


async def _capability(store_and_conn, **overrides):
    store, conn = store_and_conn
    saved = conn.fetchrow.side_effect
    conn.fetchrow.side_effect = None
    conn.fetchrow.return_value = {**_row(), **overrides}
    cap = await store.get("ws-1", "score")
    conn.fetchrow.side_effect = saved
    conn.fetchrow.reset_mock()
    return cap


class TestListVersions:
    async def test_is_scoped_to_the_workspaces_capability(self, store_and_conn):
        store, conn = store_and_conn
        conn.fetch.return_value = [_version_row()]

        versions = await store.list_versions("ws-1", "score")

        sql, *params = conn.fetch.await_args.args
        assert "WHERE c.workspace_id = $1 AND c.name = $2" in sql
        assert "ORDER BY v.version DESC" in sql
        assert params == ["ws-1", "score"]
        assert versions[0].info.name == "score"
        assert versions[0].info.input_schema == INPUT_SCHEMA
        assert versions[0].smoke_test == {"ok": True}
        assert versions[0].state == "active"


class TestRowMapping:
    async def test_decoded_row_maps_to_capability(self, store_and_conn):
        store, _conn = store_and_conn

        cap = await store.get("ws-1", "score")

        assert cap is not None
        assert cap.input_schema == INPUT_SCHEMA
        assert cap.output_schema == OUTPUT_SCHEMA
        assert cap.sample_input == {"x": 1}
        assert cap.eval_metrics == {"rmse": 1.0}
        assert isinstance(cap.eval_metrics["rmse"], float)


class TestEndpointsInUse:
    async def test_reads_every_workspace_and_maps_endpoint_names(self, store_and_conn):
        store, conn = store_and_conn
        conn.fetch.return_value = [
            {"endpoint_name": "ep-a"},
            {"endpoint_name": "ep-b"},
        ]

        assert await store.endpoints_in_use() == {"ep-a", "ep-b"}

        sql = conn.fetch.await_args.args[0]
        # Every workspace: published capabilities' endpoints, candidates', and
        # versions retired within the drain.
        assert "SELECT endpoint_name FROM capabilities" in sql
        assert "UNION" in sql
        assert "state = 'candidate'" in sql
        assert "state = 'retired' AND retired_at > NOW() - $1::interval" in sql
        assert "workspace_id" not in sql
        assert conn.fetch.await_args.args[1:] == (timedelta(0),)

    async def test_binds_the_drain(self, store_and_conn):
        store, conn = store_and_conn
        conn.fetch.return_value = []

        await store.endpoints_in_use(drain=timedelta(minutes=10))

        assert conn.fetch.await_args.args[1:] == (timedelta(minutes=10),)

    async def test_drained_endpoints_maps_each_endpoints_latest_retirement(
        self, store_and_conn
    ):
        store, conn = store_and_conn
        retired = datetime(2026, 1, 1, tzinfo=UTC)
        conn.fetch.return_value = [{"endpoint_name": "ep-a", "retired_at": retired}]

        drained = await store.drained_endpoints(
            drain=timedelta(minutes=10), within=timedelta(days=1)
        )

        sql, *params = conn.fetch.await_args.args
        assert "MAX(retired_at)" in sql
        assert "retired_at <= NOW() - $1::interval" in sql
        assert "retired_at > NOW() - $1::interval - $2::interval" in sql
        assert "GROUP BY endpoint_name" in sql
        assert "workspace_id" not in sql
        assert params == [timedelta(minutes=10), timedelta(days=1)]
        assert drained == {"ep-a": retired}


class TestNameTakenElsewhere:
    async def test_compares_canonical_names_outside_the_workspace(self, store_and_conn):
        store, conn = store_and_conn
        conn.fetchval.side_effect = None
        conn.fetchval.return_value = True

        assert await store.name_taken_elsewhere("ws-1", "storm-forecast") is True

        sql, *params = conn.fetchval.await_args.args
        assert "workspace_id <> $1" in sql
        assert "replace(name, '-', '_') = replace($2, '-', '_')" in sql
        assert params == ["ws-1", "storm-forecast"]


class TestCandidatesAndEvaluations:
    async def test_add_candidate_binds_jsonb_columns_as_python_values(
        self, store_and_conn
    ):
        store, conn = store_and_conn
        # ON CONFLICT DO NOTHING returns no id; the locked read supplies it.
        conn.fetchval.side_effect = [None]
        conn.fetch.return_value = []
        conn.fetchrow.side_effect = [
            {"id": "cap-1", "active_version_id": "ver-1"},
            {
                **_version_row(),
                "state": "candidate",
                "base_active_version_id": "ver-1",
            },
        ]

        await store.add_candidate(
            "ws-1",
            _info(
                input_schema=INPUT_SCHEMA,
                sample_input={"x": 1},
                eval_metrics={"rmse": 1.0},
            ),
            smoke_test={"ok": True},
        )

        _sql, *row_params = conn.fetchval.await_args_list[0].args
        assert row_params[7] == INPUT_SCHEMA
        assert row_params[11] == {"x": 1}
        assert row_params[12] == {"rmse": 1.0}
        lock_sql, *lock_params = conn.fetchrow.await_args_list[0].args
        assert "SELECT id, active_version_id FROM capabilities" in lock_sql
        assert "FOR UPDATE" in lock_sql
        assert lock_params == ["ws-1", "score"]
        sql, *params = conn.fetchrow.await_args_list[-1].args
        assert "INSERT INTO capability_versions" in sql
        # $7 input_schema ... $13 smoke_test, all Python values.
        assert params[6] == INPUT_SCHEMA
        assert params[10] == {"x": 1}
        assert params[12] == {"ok": True}
        # $15: the active version the candidate was registered against.
        assert "base_active_version_id" in sql
        assert params[14] == "ver-1"

    async def test_record_evaluation_binds_a_dict(self, store_and_conn):
        from fangorn.roots.mlops.capabilities.store import CapabilityEvaluation

        store, conn = store_and_conn
        candidate = {**_version_row(), "state": "candidate"}
        conn.fetchrow.side_effect = [candidate, candidate]

        await store.record_evaluation(
            "ws-1",
            "score",
            2,
            CapabilityEvaluation(
                endpoint_name="ep",
                holdout_location="s3://b/k.parquet",
                primary_metric="rmse",
                metric_value=1.0,
                rows=10,
            ),
        )

        sql, _id, bound = conn.fetchrow.await_args_list[1].args
        assert "SET evaluation = $2::jsonb" in sql
        assert isinstance(bound, dict)
        assert bound["metric_value"] == 1.0
        assert "evaluated_at" not in bound


def _candidate_row(**overrides) -> dict:
    return {
        **_version_row(),
        "id": "ver-2",
        "version": 2,
        "state": "candidate",
        "activated_at": None,
        "evaluation": {
            "endpoint_name": "ep",
            "holdout_location": "s3://b/k.parquet",
            "primary_metric": "rmse",
            "metric_value": 1.0,
            "rows": 10,
        },
        "evaluated_at": datetime.now(UTC),
        "base_active_version_id": "ver-1",
        **overrides,
    }


class TestPublishCandidate:
    """SQL, lock order and refusals; which of two racing publishes wins is the
    database's (the candidate's ``FOR UPDATE`` then the row's), as is the
    at-most-one-active-version constraint the retire-first order satisfies."""

    async def test_locks_candidate_then_row_and_publishes_in_one_transaction(
        self, store_and_conn
    ):
        store, conn = store_and_conn
        conn.fetchrow.side_effect = [
            _candidate_row(),
            {"id": "cap-1", "active_version_id": "ver-1"},
            {**_version_row(), "state": "retired"},
            {**_candidate_row(), "state": "active"},
            {**_row(), "active_version_id": "ver-2", "version": 2},
        ]

        published = await store.publish_candidate("ws-1", "score", 2)

        conn.transaction.assert_called_once()
        calls = [c.args for c in conn.fetchrow.await_args_list]
        assert "FOR UPDATE OF v" in calls[0][0]
        assert calls[0][1:] == ("ws-1", "score", 2)
        assert "FROM capabilities WHERE id = $1" in calls[1][0]
        assert "FOR UPDATE" in calls[1][0]
        assert calls[1][1:] == ("cap-1",)
        assert "SET state = 'retired'" in calls[2][0]
        assert calls[2][1:] == ("cap-1",)
        assert "SET state = 'active', published_by = $2" in calls[3][0]
        assert calls[3][1:] == ("ver-2", None)
        copy_sql, *copy_params = conn.execute.await_args.args
        assert "active_version_id = v.id" in copy_sql
        assert copy_params == ["cap-1", "ver-2"]
        assert published is not None
        assert published.version.version == 2
        assert published.replaced is not None
        assert published.replaced.state == "retired"

    @pytest.mark.parametrize(
        "candidate, active",
        [
            (None, "ver-1"),
            (_candidate_row(state="failed"), "ver-1"),
            (_candidate_row(evaluation=None, evaluated_at=None), "ver-1"),
            (_candidate_row(), "ver-3"),
        ],
        ids=["no-such-version", "not-a-candidate", "not-evaluated", "base-moved"],
    )
    async def test_refuses_and_writes_nothing(self, store_and_conn, candidate, active):
        store, conn = store_and_conn
        conn.fetchrow.side_effect = [
            candidate,
            {"id": "cap-1", "active_version_id": active},
        ]

        assert await store.publish_candidate("ws-1", "score", 2) is None

        conn.execute.assert_not_awaited()
        assert conn.fetchrow.await_count <= 2


class TestCandidateProvenanceAndRollback:
    """A rollback candidate's binds; that the version lookup is scoped to this
    capability's own versions is pinned as SQL, its result is the database's."""

    async def test_provenance_binds_a_dict_and_rollback_resolves_its_version(
        self, store_and_conn
    ):
        from fangorn.roots.mlops.capabilities.provenance import CapabilityProvenance

        store, conn = store_and_conn
        conn.fetchval.side_effect = [None, "ver-1"]
        conn.fetch.return_value = []
        provenance = CapabilityProvenance(release="r-1")
        conn.fetchrow.side_effect = [
            {"id": "cap-1", "active_version_id": "ver-3"},
            {
                **_version_row(),
                "state": "candidate",
                "provenance": provenance.model_dump(mode="json"),
                "rolled_back_from": "ver-1",
                "rollback_reason": "regressed",
            },
        ]

        version = await store.add_candidate(
            "ws-1",
            _info(),
            smoke_test={"ok": True},
            provenance=provenance,
            rolled_back_from=1,
            rollback_reason="regressed",
        )

        lookup_sql, *lookup_params = conn.fetchval.await_args_list[1].args
        assert "WHERE capability_id = $1 AND version = $2" in lookup_sql
        assert lookup_params == ["cap-1", 1]
        sql, *params = conn.fetchrow.await_args_list[-1].args
        assert "provenance, rolled_back_from, rollback_reason" in sql
        # $16 provenance (a dict, never pre-dumped), $17 the restored id, $18 why.
        assert params[15] == provenance.model_dump(mode="json")
        assert isinstance(params[15], dict)
        assert params[16:] == ["ver-1", "regressed"]
        assert version.provenance == provenance
        assert version.rolled_back_from == "ver-1"
        assert version.rolled_back_from_version == 1

    async def test_an_unknown_version_to_roll_back_to_is_not_found(
        self, store_and_conn
    ):
        from fangorn.roots.mlops.capabilities.exceptions import (
            CapabilityVersionNotFoundError,
        )

        store, conn = store_and_conn
        conn.fetchval.side_effect = [None, None]
        conn.fetchrow.side_effect = [{"id": "cap-1", "active_version_id": "ver-3"}]

        with pytest.raises(CapabilityVersionNotFoundError):
            await store.add_candidate(
                "ws-1",
                _info(),
                smoke_test={},
                rolled_back_from=9,
                rollback_reason="regressed",
            )

    @pytest.mark.parametrize(
        "rolled_back_from, reason", [(1, None), (1, ""), (None, "regressed")]
    )
    async def test_rollback_needs_both_the_version_and_the_reason(
        self, store_and_conn, rolled_back_from, reason
    ):
        store, conn = store_and_conn

        with pytest.raises(ValueError):
            await store.add_candidate(
                "ws-1",
                _info(),
                smoke_test={},
                rolled_back_from=rolled_back_from,
                rollback_reason=reason,
            )
        conn.fetchval.assert_not_awaited()

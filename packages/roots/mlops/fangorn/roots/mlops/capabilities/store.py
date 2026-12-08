"""Postgres-backed store for registered ML capabilities.

Owns the ``capabilities`` schema: one row per capability in
``capabilities``, and one row per registration of it in
``capability_versions``. A capability is published once it has an active
version; a row that holds only candidate versions is left out of every
published read. All CRUD for the
capability catalogue goes through this module — the MCP server, the
lifespan rebuild, and the REST endpoints all call the same methods.

A ``Capability`` is a plain projection of one row. ``CapabilityInfo``
(from heartwood) is the dimension used by the workspace
catalogue; MR2 doesn't write to that catalogue (workspace-object
writes happen in a follow-up MR), but the two shapes align 1:1 so the
future migration is a rename.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

import asyncpg
from pydantic import BaseModel, ConfigDict, Field

from fangorn.heartwood.db import build_pool
from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import CapabilityInfo
from fangorn.roots.mlops.capabilities.exceptions import (
    CapabilityNameTakenError,
    CapabilityVersionNotFoundError,
)
from fangorn.roots.mlops.capabilities.provenance import CapabilityProvenance
from fangorn.roots.mlops.capabilities.schema_diff import interface_hash

# No drain: a retired version's endpoint is not in use.
_NO_DRAIN = timedelta(0)

_CANONICAL_NAME_CONSTRAINT = "uq_capabilities_canonical_name"


async def _insert_owned(
    conn: asyncpg.Connection, query: str, workspace_id: str, name: str, *args: Any
) -> Any:
    """Run a ``capabilities`` insert, refusing a name another row owns.

    The insert runs in a savepoint so the transaction survives a violation of
    the global name index. A violation by this workspace's own row of the same
    name is a concurrent registration, reported like the ``ON CONFLICT`` path
    reports it: ``None``.

    Raises:
        CapabilityNameTakenError: Another workspace, or another spelling in this
            workspace, owns the canonical name.
    """
    try:
        async with conn.transaction():
            return await conn.fetchval(query, workspace_id, name, *args)
    except asyncpg.UniqueViolationError as e:
        if e.constraint_name != _CANONICAL_NAME_CONSTRAINT:
            raise
        owner = await conn.fetchrow(
            "SELECT workspace_id, name FROM capabilities "
            "WHERE replace(name, '-', '_') = replace($1, '-', '_')",
            name,
        )
        if owner is None or (owner["workspace_id"], owner["name"]) == (
            workspace_id,
            name,
        ):
            return None
        holder = (
            f"{owner['name']!r} in this workspace"
            if owner["workspace_id"] == workspace_id
            else "another workspace"
        )
        raise CapabilityNameTakenError(
            f"Capability name {name!r} is already used by {holder}. "
            "Choose a different name."
        ) from e


class Capability(BaseModel):
    """One registered capability row.

    Attributes mirror :class:`fangorn.heartwood.models.CapabilityInfo` plus the
    ``workspace_id`` scope and a store-assigned ``id``. Pydantic
    (not a stdlib dataclass) to stay consistent with the rest of the
    Fangorn data-model surface — every other WorkspaceObject and
    dimension is a ``BaseModel``.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    workspace_id: str
    name: str
    endpoint_name: str
    model_name: str
    # ``model_ref`` is the WorkspaceObject id of the underlying
    model_ref: str | None = None
    description: str
    instructions: str
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    dataset_ids: list[str] = Field(default_factory=list)
    # Transport kind — drives the wire-adapter used by the register-time
    # smoke test and the invocation handler. See
    # :mod:`fangorn.roots.mlops.common.capability_transport`.
    kind: CapabilityKind = CapabilityKind.TABULAR
    sample_input: dict[str, Any] | None = None
    eval_metrics: dict[str, float] | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # The active version, which the row copies, and its number. None for a row
    # that holds only candidates. A row an older server re-registered has moved
    # on from its version, and gets a new one on its next registration.
    active_version_id: str | None = None
    version: int | None = None

    def to_info(self) -> CapabilityInfo:
        """Project to the public-facing dimension type."""
        return CapabilityInfo(
            name=self.name,
            endpoint_name=self.endpoint_name,
            model_name=self.model_name,
            model_ref=self.model_ref,
            description=self.description,
            instructions=self.instructions,
            input_schema=self.input_schema,
            output_schema=self.output_schema,
            dataset_ids=list(self.dataset_ids),
            kind=self.kind,
            sample_input=(
                dict(self.sample_input) if self.sample_input is not None else None
            ),
            eval_metrics=(
                dict(self.eval_metrics) if self.eval_metrics is not None else None
            ),
        )


class VersionState(StrEnum):
    """Where a capability version is in its lifecycle."""

    CANDIDATE = "candidate"
    ACTIVE = "active"
    FAILED = "failed"
    RETIRED = "retired"


class CapabilityEvaluation(BaseModel):
    """A candidate endpoint's immutable score on its held-out rows."""

    model_config = ConfigDict(frozen=True)

    endpoint_name: str
    holdout_location: str
    target: str | None = None
    primary_metric: str
    metric_value: float
    baseline_value: float | None = None
    rows: int = Field(gt=0)
    evaluated_at: str | None = None


class CapabilityVersion(BaseModel):
    """One registration of a capability, as it was registered.

    The database refuses any change to a version except a state move and its
    one candidate-only evaluation, and stamps their timestamps.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    capability_id: str
    version: int
    state: VersionState
    # What was registered.
    info: CapabilityInfo
    # The register-time smoke report, or None when no smoke test ran.
    smoke_test: dict[str, Any] | None = None
    # SHA-256 of the interface (kind and schemas); None if recorded before it was.
    schema_hash: str | None = None
    # The endpoint score stored once before a candidate becomes publishable.
    evaluation: CapabilityEvaluation | None = None
    # Active version this candidate was compared against at registration time.
    base_active_version_id: str | None = None
    # What it was built from and runs on, recorded once at registration.
    provenance: CapabilityProvenance | None = None
    # The earlier version of this capability a rollback restored, and why.
    rolled_back_from: str | None = None
    # That version's number; None when it was not read with this version.
    rolled_back_from_version: int | None = None
    rollback_reason: str | None = None
    # The principal that published it; None before publication.
    published_by: str | None = None
    # Copied from a capability registered before versions were recorded.
    backfilled: bool = False
    created_at: str | None = None
    activated_at: str | None = None
    retired_at: str | None = None


class PublishedVersion(BaseModel):
    """A candidate that became its capability's active version."""

    model_config = ConfigDict(frozen=True)

    # The capability row, now a copy of the published version.
    capability: Capability
    version: CapabilityVersion
    # The version it replaced, now retired; None for a first publish.
    replaced: CapabilityVersion | None = None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _content(row: asyncpg.Record) -> dict[str, Any]:
    """The registered fields a capability row shares with its versions."""
    # The pool's jsonb codec decodes the jsonb columns.
    sample_input = row["sample_input"]
    eval_metrics = row["eval_metrics"]
    return {
        "endpoint_name": row["endpoint_name"],
        "model_name": row["model_name"],
        "model_ref": row["model_ref"],
        "description": row["description"] or "",
        "instructions": row["instructions"] or "",
        "input_schema": dict(row["input_schema"] or {}),
        "output_schema": dict(row["output_schema"] or {}),
        "dataset_ids": list(row["dataset_ids"] or []),
        "kind": CapabilityKind(row["kind"] or CapabilityKind.TABULAR),
        "sample_input": dict(sample_input) if sample_input is not None else None,
        "eval_metrics": (
            {k: float(v) for k, v in dict(eval_metrics).items()}
            if eval_metrics is not None
            else None
        ),
    }


def _row_to_capability(row: asyncpg.Record) -> Capability:
    active_version_id = row["active_version_id"]
    return Capability(
        id=str(row["id"]),
        workspace_id=row["workspace_id"],
        name=row["name"],
        **_content(row),
        created_at=_iso(row["created_at"]),
        updated_at=_iso(row["updated_at"]),
        active_version_id=str(active_version_id) if active_version_id else None,
        version=row["version"],
    )


def _row_to_version(row: asyncpg.Record, name: str) -> CapabilityVersion:
    # The pool's jsonb codec decodes the jsonb columns.
    evaluation = row["evaluation"]
    return CapabilityVersion(
        id=str(row["id"]),
        capability_id=str(row["capability_id"]),
        version=row["version"],
        state=VersionState(row["state"]),
        info=CapabilityInfo(name=name, **_content(row)),
        smoke_test=row["smoke_test"],
        schema_hash=row["schema_hash"],
        evaluation=(
            CapabilityEvaluation(
                **evaluation,
                evaluated_at=_iso(row["evaluated_at"]),
            )
            if evaluation is not None
            else None
        ),
        base_active_version_id=(
            str(row["base_active_version_id"])
            if row["base_active_version_id"]
            else None
        ),
        provenance=(
            CapabilityProvenance.model_validate(provenance)
            if (provenance := row.get("provenance")) is not None
            else None
        ),
        published_by=row.get("published_by"),
        rolled_back_from=(
            str(rolled_back_from)
            if (rolled_back_from := row.get("rolled_back_from"))
            else None
        ),
        rolled_back_from_version=row.get("rolled_back_from_version"),
        rollback_reason=row.get("rollback_reason"),
        backfilled=row["backfilled"],
        created_at=_iso(row["created_at"]),
        activated_at=_iso(row["activated_at"]),
        retired_at=_iso(row["retired_at"]),
    )


# A version read also names the number of the version it rolled back to.
_SELECT_VERSIONS = """
    SELECT v.*, r.version AS rolled_back_from_version
    FROM capability_versions v
    JOIN capabilities c ON c.id = v.capability_id
    LEFT JOIN capability_versions r ON r.id = v.rolled_back_from
"""

# A capability read also names its active version's number.
_SELECT_CAPABILITIES = """
    SELECT c.*, v.version FROM capabilities c
    LEFT JOIN capability_versions v ON v.id = c.active_version_id
"""


def _content_params(info: CapabilityInfo) -> tuple[Any, ...]:
    """``info``'s content, in the column order the inserts below use.

    jsonb values are bound as Python values: the shared pool's codec encodes
    them, and a JSON-text string would land as a jsonb string scalar.
    """
    return (
        info.endpoint_name,
        info.model_name,
        info.model_ref,
        info.description,
        info.instructions,
        info.input_schema,
        info.output_schema,
        list(info.dataset_ids),
        CapabilityKind(info.kind).value,
        info.sample_input,
        info.eval_metrics,
    )


async def _unchanged(
    conn: asyncpg.Connection, workspace_id: str, info: CapabilityInfo
) -> Capability | None:
    """The row, locked, when it and its active version already register ``info``.

    Both are compared because a row an older server re-registered has moved
    on from its version. The current row is returned, not the caller's read of
    it, so a registration that landed since that read is never undone.
    """
    row = await conn.fetchrow(
        _SELECT_CAPABILITIES
        + "WHERE c.workspace_id = $1 AND c.name = $2 FOR UPDATE OF c",
        workspace_id,
        info.name,
    )
    if row is None or row["active_version_id"] is None:
        return None
    current = _row_to_capability(row)
    active = _row_to_version(
        await conn.fetchrow(
            "SELECT * FROM capability_versions WHERE id = $1",
            row["active_version_id"],
        ),
        current.name,
    )
    return current if current.to_info() == info == active.info else None


async def _matching_candidate(
    conn: asyncpg.Connection, capability_id: Any, info: CapabilityInfo
) -> CapabilityVersion | None:
    """A candidate of the capability that registered exactly ``info``."""
    rows = await conn.fetch(
        """
        SELECT * FROM capability_versions
        WHERE capability_id = $1 AND state = 'candidate' AND endpoint_name = $2
        """,
        capability_id,
        info.endpoint_name,
    )
    for row in rows:
        if (candidate := _row_to_version(row, info.name)).info == info:
            return candidate
    return None


class CapabilitiesStore:
    """Postgres-backed capability catalogue."""

    def __init__(
        self,
        dsn: str,
        pool_size: int = 5,
        iam_auth: bool = False,
        region: str | None = None,
    ):
        self._dsn = dsn
        self._pool_size = pool_size
        self._iam_auth = iam_auth
        self._region = region
        self._pool: asyncpg.Pool | None = None

    async def initialize(self) -> None:
        """Open the connection pool. Schema is created by db-init."""
        # The factory supplies the connect/command timeouts and the jsonb codec.
        # The command-timeout audit flags no capabilities query, so the 10 s
        # default stands.
        self._pool = await build_pool(
            self._dsn,
            search_path="capabilities",
            min_size=1,
            max_size=self._pool_size,
            iam_auth=self._iam_auth,
            region=self._region,
            application_name="roots-mlops-capabilities",
        )
        logger.info("CapabilitiesStore initialized")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _pool_or_raise(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError(
                "CapabilitiesStore not initialized — call initialize() first"
            )
        return self._pool

    async def list_all(self) -> list[Capability]:
        """Return every published capability across all workspaces.

        Used by the MCP server's startup tool-rebuild. Callers are
        trusted (the server itself), not end-user agents — no
        per-request workspace filter.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                _SELECT_CAPABILITIES + "WHERE c.active_version_id IS NOT NULL "
                "ORDER BY c.workspace_id, c.name"
            )
        return [_row_to_capability(r) for r in rows]

    async def endpoints_in_use(self, *, drain: timedelta = _NO_DRAIN) -> set[str]:
        """Every endpoint a capability serves from or a candidate is on.

        In any workspace, for the endpoint reaper, a trusted caller in this
        server.

        Args:
            drain: Also count the endpoint of a version retired less than this
                long ago, which may still be answering calls made before it was
                replaced.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT endpoint_name FROM capabilities
                WHERE active_version_id IS NOT NULL
                UNION
                SELECT endpoint_name FROM capability_versions
                WHERE state = 'candidate'
                UNION
                SELECT endpoint_name FROM capability_versions
                WHERE state = 'retired' AND retired_at > NOW() - $1::interval
                """,
                drain,
            )
        return {row["endpoint_name"] for row in rows}

    async def drained_endpoints(
        self, *, drain: timedelta, within: timedelta
    ) -> dict[str, datetime]:
        """Endpoints of versions retired more than ``drain`` ago, in any workspace.

        The endpoint reaper deletes these once nothing uses them, however young
        they are, but only an InferenceService that already existed when its
        version was retired: a newer one under the same name is a new deployment.
        Only versions retired within ``within`` before that are read: an endpoint
        retired earlier is old enough for the reaper's own age rule.

        Args:
            drain: How long a retired version's endpoint keeps serving.
            within: How far back past the drain to look.

        Returns:
            Each endpoint's latest retirement time.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT endpoint_name, MAX(retired_at) AS retired_at
                FROM capability_versions
                WHERE state = 'retired'
                  AND retired_at <= NOW() - $1::interval
                  AND retired_at > NOW() - $1::interval - $2::interval
                GROUP BY endpoint_name
                """,
                drain,
                within,
            )
        return {row["endpoint_name"]: row["retired_at"] for row in rows}

    async def endpoint_users(self, workspace_id: str, endpoint_name: str) -> list[str]:
        """This workspace's capabilities that serve from or have a candidate on it."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT c.name FROM capabilities c
                WHERE c.workspace_id = $1 AND c.endpoint_name = $2
                  AND c.active_version_id IS NOT NULL
                UNION
                SELECT c.name FROM capability_versions v
                JOIN capabilities c ON c.id = v.capability_id
                WHERE c.workspace_id = $1 AND v.endpoint_name = $2
                  AND v.state = 'candidate'
                ORDER BY name
                """,
                workspace_id,
                endpoint_name,
            )
        return [row["name"] for row in rows]

    async def name_taken_elsewhere(self, workspace_id: str, name: str) -> bool:
        """Whether another workspace owns ``name``, however it spells ``-`` and ``_``.

        Registration asks this before it spends time smoke-testing an endpoint
        the name would refuse. The unique index still decides a race.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            return bool(
                await conn.fetchval(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM capabilities
                        WHERE workspace_id <> $1
                          AND replace(name, '-', '_') = replace($2, '-', '_')
                    )
                    """,
                    workspace_id,
                    name,
                )
            )

    async def fail_candidates(self, workspace_id: str, endpoint_name: str) -> None:
        """Mark this workspace's candidates on a deleted endpoint failed.

        A capability left with no active version and no candidate is deleted
        with its versions, so its name can be registered again.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn, conn.transaction():
            failed = await conn.fetch(
                """
                UPDATE capability_versions v SET state = 'failed'
                FROM capabilities c
                WHERE c.id = v.capability_id AND c.workspace_id = $1
                  AND v.endpoint_name = $2 AND v.state = 'candidate'
                RETURNING v.capability_id
                """,
                workspace_id,
                endpoint_name,
            )
            ids = list({row["capability_id"] for row in failed})
            if not ids:
                return
            # A candidate being added holds its row until it commits. Waiting
            # here lets the delete below, a new statement, see that candidate.
            await conn.execute(
                """
                SELECT 1 FROM capabilities
                WHERE id = ANY($1::uuid[]) AND active_version_id IS NULL
                ORDER BY id FOR UPDATE
                """,
                ids,
            )
            await conn.execute(
                """
                DELETE FROM capabilities c
                WHERE c.id = ANY($1::uuid[]) AND c.active_version_id IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM capability_versions v
                      WHERE v.capability_id = c.id AND v.state = 'candidate'
                  )
                """,
                ids,
            )

    async def list_for_workspace(self, workspace_id: str) -> list[Capability]:
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                _SELECT_CAPABILITIES
                + "WHERE c.workspace_id = $1 AND c.active_version_id IS NOT NULL "
                "ORDER BY c.name",
                workspace_id,
            )
        return [_row_to_capability(r) for r in rows]

    async def get(self, workspace_id: str, name: str) -> Capability | None:
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                _SELECT_CAPABILITIES + "WHERE c.workspace_id = $1 AND c.name = $2",
                workspace_id,
                name,
            )
        return _row_to_capability(row) if row else None

    async def add_candidate(
        self,
        workspace_id: str,
        info: CapabilityInfo,
        *,
        smoke_test: dict[str, Any],
        provenance: CapabilityProvenance | None = None,
        rolled_back_from: int | None = None,
        rollback_reason: str | None = None,
    ) -> CapabilityVersion:
        """Record ``info`` as a candidate version, leaving the active one serving.

        A name with no row yet gets one with no active version, which the
        published reads leave out. A candidate identical to one already recorded
        is returned instead of a second one.

        Args:
            workspace_id: Workspace the capability belongs to.
            info: The candidate to record.
            smoke_test: Its register-time smoke report.
            provenance: What it was built from and runs on, written once.
            rolled_back_from: For a rollback, the number of the earlier version
                of this capability it restores. Recorded with
                ``rollback_reason`` as its id, written once.
            rollback_reason: Why it is rolled back; required with
                ``rolled_back_from``.

        Returns:
            The candidate.

        Raises:
            RuntimeError: The capability was deleted while this ran.
            CapabilityVersionNotFoundError: ``rolled_back_from`` names no
                version of this capability.
            ValueError: Only one of ``rolled_back_from`` and ``rollback_reason``
                was given.
        """
        if (rolled_back_from is None) != (not rollback_reason):
            raise ValueError(
                "rolled_back_from and rollback_reason are recorded together"
            )
        pool = self._pool_or_raise()
        async with pool.acquire() as conn, conn.transaction():
            # The row stays locked until commit, so versions are numbered one at
            # a time.
            await _insert_owned(
                conn,
                """
                INSERT INTO capabilities (
                    workspace_id, name, endpoint_name, model_name,
                    model_ref, description, instructions,
                    input_schema, output_schema, dataset_ids,
                    kind, sample_input, eval_metrics
                ) VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9::jsonb, $10,
                    $11, $12::jsonb, $13::jsonb
                )
                ON CONFLICT (workspace_id, name) DO NOTHING
                """,
                workspace_id,
                info.name,
                *_content_params(info),
            )
            capability = await conn.fetchrow(
                """
                SELECT id, active_version_id FROM capabilities
                WHERE workspace_id = $1 AND name = $2 FOR UPDATE
                """,
                workspace_id,
                info.name,
            )
            if capability is None:
                raise RuntimeError(f"Capability {info.name!r} was deleted meanwhile")
            capability_id = capability["id"]
            base_active_version_id = capability["active_version_id"]
            rolled_back_from_id = None
            if rolled_back_from is not None:
                rolled_back_from_id = await conn.fetchval(
                    """
                    SELECT id FROM capability_versions
                    WHERE capability_id = $1 AND version = $2
                    """,
                    capability_id,
                    rolled_back_from,
                )
                if rolled_back_from_id is None:
                    raise CapabilityVersionNotFoundError(
                        f"Capability {info.name!r} has no version "
                        f"{rolled_back_from} to roll back to."
                    )
            if existing := await _matching_candidate(conn, capability_id, info):
                return existing
            row = await conn.fetchrow(
                """
                INSERT INTO capability_versions (
                    capability_id, version, state, endpoint_name, model_name,
                    model_ref, description, instructions, input_schema,
                    output_schema, dataset_ids, kind, sample_input,
                    eval_metrics, smoke_test, schema_hash, base_active_version_id,
                    provenance, rolled_back_from, rollback_reason
                ) VALUES (
                    $1,
                    (SELECT COALESCE(MAX(version), 0) + 1
                     FROM capability_versions WHERE capability_id = $1),
                    'candidate', $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9,
                    $10, $11::jsonb, $12::jsonb, $13::jsonb, $14, $15, $16::jsonb,
                    $17, $18
                )
                RETURNING *
                """,
                capability_id,
                *_content_params(info),
                smoke_test,
                interface_hash(info),
                base_active_version_id,
                provenance.model_dump(mode="json") if provenance is not None else None,
                rolled_back_from_id,
                rollback_reason,
            )
        version = _row_to_version(row, info.name)
        if rolled_back_from_id is not None:
            version = version.model_copy(
                update={"rolled_back_from_version": rolled_back_from}
            )
        return version

    async def list_versions(
        self, workspace_id: str, name: str
    ) -> list[CapabilityVersion]:
        """Every version of one capability, newest first."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                _SELECT_VERSIONS
                + """
                WHERE c.workspace_id = $1 AND c.name = $2
                ORDER BY v.version DESC
                """,
                workspace_id,
                name,
            )
        return [_row_to_version(r, name) for r in rows]

    async def get_version(
        self, workspace_id: str, name: str, version: int
    ) -> CapabilityVersion | None:
        """Return one capability version in the caller's workspace."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                _SELECT_VERSIONS
                + """
                WHERE c.workspace_id = $1 AND c.name = $2 AND v.version = $3
                """,
                workspace_id,
                name,
                version,
            )
        return _row_to_version(row, name) if row else None

    async def record_evaluation(
        self,
        workspace_id: str,
        name: str,
        version: int,
        evaluation: CapabilityEvaluation,
    ) -> CapabilityVersion | None:
        """Write a candidate's evaluation once, or return the recorded version.

        The version row is locked before its state and existing evaluation are
        examined. That makes concurrent evaluator calls deterministic: one
        stores the result and the other receives it, while a candidate that was
        published or failed while scoring is never modified.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """
                SELECT v.* FROM capability_versions v
                JOIN capabilities c ON c.id = v.capability_id
                WHERE c.workspace_id = $1 AND c.name = $2 AND v.version = $3
                FOR UPDATE OF v
                """,
                workspace_id,
                name,
                version,
            )
            if row is None:
                return None
            current = _row_to_version(row, name)
            if current.state is not VersionState.CANDIDATE or current.evaluation:
                return current
            row = await conn.fetchrow(
                """
                UPDATE capability_versions
                SET evaluation = $2::jsonb
                WHERE id = $1
                RETURNING *
                """,
                current.id,
                evaluation.model_dump(mode="json", exclude={"evaluated_at"}),
            )
        return _row_to_version(row, name)

    async def publish_candidate(
        self,
        workspace_id: str,
        name: str,
        version: int,
        *,
        published_by: str | None = None,
    ) -> PublishedVersion | None:
        """Make an evaluated candidate its capability's active version.

        The candidate and then the capability's row are locked, the order in
        which failing a candidate takes them, and the candidate is published
        only while it is still an evaluated candidate and the active version
        is still the one it was registered against. In one transaction it
        becomes active, the version it replaces is retired, and the row becomes
        a copy of it.

        Args:
            workspace_id: Workspace the capability belongs to.
            name: Capability name.
            version: The candidate's version number.
            published_by: The principal publishing it, recorded on the version.

        Returns:
            The published version, or None when no such evaluated candidate
            exists or another version became active since it was registered,
            in which case nothing was written.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn, conn.transaction():
            candidate_row = await conn.fetchrow(
                """
                SELECT v.* FROM capability_versions v
                JOIN capabilities c ON c.id = v.capability_id
                WHERE c.workspace_id = $1 AND c.name = $2 AND v.version = $3
                FOR UPDATE OF v
                """,
                workspace_id,
                name,
                version,
            )
            if candidate_row is None:
                return None
            row = await conn.fetchrow(
                "SELECT id, active_version_id FROM capabilities WHERE id = $1 "
                "FOR UPDATE",
                candidate_row["capability_id"],
            )
            if row is None:
                return None
            candidate = _row_to_version(candidate_row, name)
            active_id = row["active_version_id"]
            if (
                candidate.state is not VersionState.CANDIDATE
                or candidate.evaluation is None
                or (str(active_id) if active_id else None)
                != candidate.base_active_version_id
            ):
                return None
            # Retire first: a capability has at most one active version.
            replaced = await conn.fetchrow(
                """
                UPDATE capability_versions SET state = 'retired'
                WHERE capability_id = $1 AND state = 'active'
                RETURNING *
                """,
                row["id"],
            )
            activated = await conn.fetchrow(
                """
                UPDATE capability_versions SET state = 'active', published_by = $2
                WHERE id = $1 RETURNING *
                """,
                candidate_row["id"],
                published_by,
            )
            await conn.execute(
                """
                UPDATE capabilities c SET
                    endpoint_name = v.endpoint_name,
                    model_name = v.model_name,
                    model_ref = v.model_ref,
                    description = v.description,
                    instructions = v.instructions,
                    input_schema = v.input_schema,
                    output_schema = v.output_schema,
                    dataset_ids = v.dataset_ids,
                    kind = v.kind,
                    sample_input = v.sample_input,
                    eval_metrics = v.eval_metrics,
                    active_version_id = v.id
                FROM capability_versions v
                WHERE c.id = $1 AND v.id = $2
                """,
                row["id"],
                candidate_row["id"],
            )
            published = await conn.fetchrow(
                _SELECT_CAPABILITIES + "WHERE c.id = $1", row["id"]
            )
        return PublishedVersion(
            capability=_row_to_capability(published),
            version=_row_to_version(activated, name),
            replaced=_row_to_version(replaced, name) if replaced else None,
        )

    async def upsert(
        self,
        workspace_id: str,
        info: CapabilityInfo,
        *,
        expected: Capability | None,
        smoke_test: dict[str, Any] | None,
    ) -> Capability | None:
        """Register ``info`` as the capability's next version and activate it.

        Re-registration under the same ``(workspace_id, name)`` — the
        common case when a model is retrained and redeployed — updates
        in place, preserving the row id. The row becomes a copy of the new
        version and the version it replaces is retired, all in one
        transaction. A registration the row and its active version already
        hold writes nothing. The Xylem refresh that follows a successful
        upsert picks up the new input schema / description.

        Args:
            workspace_id: Workspace the capability belongs to.
            info: The capability to write.
            expected: The row as the caller read it, or None if it found no
                row. An existing row is updated only while it still has this
                row's endpoint and active version, so a None never overwrites
                one.
            smoke_test: The register-time smoke report, or None if none ran.

        Returns:
            The row, or None when another write changed or created the row
            since the caller read it, in which case nothing was written.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn, conn.transaction():
            if expected is not None and (
                current := await _unchanged(conn, workspace_id, info)
            ):
                return current
            capability_id = await _insert_owned(
                conn,
                """
                INSERT INTO capabilities (
                    workspace_id, name, endpoint_name, model_name,
                    model_ref, description, instructions,
                    input_schema, output_schema, dataset_ids,
                    kind, sample_input, eval_metrics
                ) VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9::jsonb, $10,
                    $11, $12::jsonb, $13::jsonb
                )
                ON CONFLICT (workspace_id, name) DO UPDATE SET
                    endpoint_name = EXCLUDED.endpoint_name,
                    model_name = EXCLUDED.model_name,
                    model_ref = EXCLUDED.model_ref,
                    description = EXCLUDED.description,
                    instructions = EXCLUDED.instructions,
                    input_schema = EXCLUDED.input_schema,
                    output_schema = EXCLUDED.output_schema,
                    dataset_ids = EXCLUDED.dataset_ids,
                    kind = EXCLUDED.kind,
                    sample_input = EXCLUDED.sample_input,
                    eval_metrics = EXCLUDED.eval_metrics,
                    updated_at = NOW()
                WHERE capabilities.endpoint_name = $14
                  AND capabilities.active_version_id IS NOT DISTINCT FROM $15::uuid
                RETURNING id
                """,
                workspace_id,
                info.name,
                *_content_params(info),
                expected.endpoint_name if expected else None,
                expected.active_version_id if expected else None,
            )
            if capability_id is None:
                return None
            # Retire first: a capability has at most one active version.
            await conn.execute(
                """
                UPDATE capability_versions SET state = 'retired'
                WHERE capability_id = $1 AND state = 'active'
                """,
                capability_id,
            )
            version_id = await conn.fetchval(
                """
                INSERT INTO capability_versions (
                    capability_id, version, state, endpoint_name, model_name,
                    model_ref, description, instructions, input_schema,
                    output_schema, dataset_ids, kind, sample_input,
                    eval_metrics, smoke_test, schema_hash
                )
                SELECT
                    c.id,
                    COALESCE(
                        (SELECT MAX(v.version) FROM capability_versions v
                         WHERE v.capability_id = c.id),
                        0
                    ) + 1,
                    'active', c.endpoint_name, c.model_name, c.model_ref,
                    c.description, c.instructions, c.input_schema,
                    c.output_schema, c.dataset_ids, c.kind, c.sample_input,
                    c.eval_metrics, $2::jsonb, $3
                FROM capabilities c WHERE c.id = $1
                RETURNING id
                """,
                capability_id,
                smoke_test,
                interface_hash(info),
            )
            await conn.execute(
                "UPDATE capabilities SET active_version_id = $2 WHERE id = $1",
                capability_id,
                version_id,
            )
            row = await conn.fetchrow(
                _SELECT_CAPABILITIES + "WHERE c.id = $1", capability_id
            )
        return _row_to_capability(row)

    async def delete(self, workspace_id: str, name: str) -> bool:
        """Delete one capability. Returns True if a row was removed."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            result = await conn.execute(
                """
                DELETE FROM capabilities
                WHERE workspace_id = $1 AND name = $2
                """,
                workspace_id,
                name,
            )
        return result == "DELETE 1"

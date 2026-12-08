"""Submits capability builds and reports on them for the turn that asks."""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING

from opentelemetry import propagate
from pydantic import TypeAdapter

from fangorn.entmoot.application.builds.records import RESULT_FIELD, record_result
from fangorn.entmoot.application.builds.session_lock import BuildSessionLock
from fangorn.entmoot.application.execution_lease import is_leased
from fangorn.entmoot.application.job_handoff import (
    JOB_STREAM,
    job_fields,
    stash_auth_token,
)
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.models.build import (
    BUILD_STATUS_MAX_WAIT_S,
    BuildFailed,
    BuildResult,
    BuildSpec,
    BuildStage,
    BuildStatus,
)
from fangorn.entmoot.domain.models.build_job import ModelBuildJobPayload
from fangorn.entmoot.utils import nanoid
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore
    from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway
    from fangorn.heartwood.utils.context import RequestContext

_EXECUTION_TYPE = "model_build"
_SPEC_FIELD = "build_spec"
# Lists the workspace's capabilities with each one's active schemas.
_LIST_CAPABILITIES = "roots-mlops-capabilities_ListCapabilities"
_LATEST_KEY = "automl:latest:{workspace_id}:{session_id}"
_LATEST_TTL_S = 7 * 24 * 3600
# Covers the wait for a free worker on top of the build's own budget.
_LOCK_QUEUE_MARGIN_S = 600
_RESULT = TypeAdapter(BuildResult)
# States in which only a worker can move the build on.
_WORKER_OWNED = frozenset({ExecutionStatus.RUNNING, ExecutionStatus.CANCELLING})


class BuildRequestError(Exception):
    """A request the service refuses, worded for the agent that made it."""


class BuildService:
    """The operations behind ``automl.submit``, ``status`` and ``cancel``.

    Every call is made from a chat turn and identified by that turn's execution
    id. The session a build belongs to is read from the turn's execution hash,
    never taken from the caller.

    Args:
        valkey: Store holding execution hashes, locks and the job stream.
        gateway: Catalogue lookups for submit-time validation.
        train_timeout_s: The build's training budget, which bounds the lock.
        deploy_timeout_s: The build's deploy budget, which bounds the lock.
        poll_interval_s: Seconds between checks while ``status`` waits.
    """

    def __init__(
        self,
        valkey: IKeyValueStore,
        gateway: IToolGateway,
        *,
        train_timeout_s: float,
        deploy_timeout_s: float,
        poll_interval_s: float = 2.0,
    ) -> None:
        self._valkey = valkey
        self._gateway = gateway
        self._lock_ttl_s = int(
            train_timeout_s + deploy_timeout_s + _LOCK_QUEUE_MARGIN_S
        )
        self._poll_interval_s = poll_interval_s

    async def submit(
        self, spec: BuildSpec, context: RequestContext, *, execution_id: str | None
    ) -> BuildStatus:
        """Queue ``spec`` as the calling session's one in-flight build.

        Raises:
            BuildRequestError: The call is not from a chat turn, the capability
                name is too long, the dataset or target does not exist, or the
                session already has a build.
        """
        session_id = await self._session_of(execution_id, context)
        name = spec.capability_name
        if len(name) > MAX_CAPABILITY_NAME_LENGTH:
            raise BuildRequestError(
                f"capability_name {name!r} has {len(name)} characters; use at "
                f"most {MAX_CAPABILITY_NAME_LENGTH}."
            )
        await self._check_dataset(spec)
        spec = await self._with_interface(spec)

        build_id = nanoid()
        lock = BuildSessionLock(self._valkey, context.workspace_id, session_id)
        if not await lock.acquire(build_id, ttl_s=self._lock_ttl_s):
            holder = await lock.holder()
            raise BuildRequestError(
                f"Build {holder or 'another build'} is still in progress for this "
                "conversation. Check it with automl.status(), or stop it with "
                "automl.cancel(), before submitting another."
            )
        try:
            await self._valkey.put(
                self._latest_key(context.workspace_id, session_id),
                build_id,
                ttl=_LATEST_TTL_S,
            )
            await self._enqueue(build_id, session_id, spec, context)
        except Exception:
            await lock.release(build_id)
            raise
        return BuildStatus(build_id=build_id, status="queued", spec=spec)

    async def status(
        self,
        context: RequestContext,
        *,
        execution_id: str | None,
        build_id: str | None = None,
        wait_s: float = 0.0,
    ) -> BuildStatus:
        """Report a build, waiting up to ``wait_s`` for it to finish.

        With no ``build_id`` this reports the session's latest build. The wait
        is capped at ``BUILD_STATUS_MAX_WAIT_S``.

        Raises:
            BuildRequestError: There is no such build in this workspace.
        """
        build_id = build_id or await self._latest(execution_id, context)
        wait_s = min(max(wait_s, 0.0), BUILD_STATUS_MAX_WAIT_S)
        deadline = time.monotonic() + wait_s
        while True:
            lifecycle = await self._settle_if_lost(await self._load(build_id, context))
            if lifecycle.is_terminal or time.monotonic() >= deadline:
                return self._to_status(lifecycle)
            await asyncio.sleep(self._poll_interval_s)

    async def cancel(
        self,
        context: RequestContext,
        *,
        execution_id: str | None,
        build_id: str | None = None,
    ) -> BuildStatus:
        """Stop a build. A queued build ends at once; a running one at its next step.

        Raises:
            BuildRequestError: There is no such build in this workspace.
        """
        build_id = build_id or await self._latest(execution_id, context)
        lifecycle = await self._load(build_id, context)
        if lifecycle.is_terminal or lifecycle.status is ExecutionStatus.CANCELLING:
            return self._to_status(lifecycle)
        was_queued = lifecycle.status is ExecutionStatus.QUEUED
        await lifecycle.request_cancel()
        if was_queued:
            await lifecycle.complete()
            await self._release_lock(lifecycle, build_id)
        return self._to_status(lifecycle)

    async def _session_of(
        self, execution_id: str | None, context: RequestContext
    ) -> str:
        state = (
            await self._valkey.hgetall(f"exec:{execution_id}") if execution_id else {}
        )
        session_id = state.get("session_id")
        if not session_id or state.get("workspace_id") != context.workspace_id:
            raise BuildRequestError(
                "Builds belong to a chat conversation, and this call did not come "
                "from one."
            )
        return session_id

    async def _check_dataset(self, spec: BuildSpec) -> None:
        if spec.dataset_id is None:
            return
        columns = await self._gateway.get_dataset_columns(spec.dataset_id)
        if columns is None:
            raise BuildRequestError(
                f"Dataset {spec.dataset_id!r} does not exist in this workspace."
            )
        if spec.target and spec.target not in columns:
            raise BuildRequestError(
                f"Dataset {spec.dataset_id!r} has no column {spec.target!r}. "
                f"Its columns: {', '.join(columns)}."
            )

    async def _with_interface(self, spec: BuildSpec) -> BuildSpec:
        """``spec`` with the schemas it left out taken from its capability.

        A retrain keeps the interface callers use. Re-writing it by hand each
        time drifts in ways publish refuses as breaking (an ``integer`` feature
        written as ``number``), so a retrain leaves the schemas out and this
        fills them from the capability's active version, as a re-register does.

        Raises:
            BuildRequestError: A schema is left out and no capability of the
                name exists, or the capability could not be looked up.
        """
        recipe = spec.recipe
        if recipe.input_schema is not None and recipe.output_schema is not None:
            return spec
        name = spec.capability_name
        result = await self._gateway.invoke_tool(_LIST_CAPABILITIES, {})
        if result.is_error:
            raise BuildRequestError(
                f"Could not look up capability {name!r} to keep its interface: "
                f"{result.error_message or 'the lookup failed'}. Pass "
                "recipe.input_schema and recipe.output_schema, or retry."
            )
        listed = json.loads("".join(c.get_text() for c in result.content) or "[]")
        active = next((c for c in listed if c.get("name") == name), None)
        if active is None:
            raise BuildRequestError(
                f"There is no capability named {name!r} to retrain, so the build "
                "needs recipe.input_schema and recipe.output_schema."
            )
        filled = recipe.model_copy(
            update={
                "input_schema": (
                    active.get("input_schema")
                    if recipe.input_schema is None
                    else recipe.input_schema
                ),
                "output_schema": (
                    active.get("output_schema")
                    if recipe.output_schema is None
                    else recipe.output_schema
                ),
            }
        )
        return spec.model_copy(update={"recipe": filled})

    async def _enqueue(
        self,
        build_id: str,
        session_id: str,
        spec: BuildSpec,
        context: RequestContext,
    ) -> None:
        token_ref, request_context = await stash_auth_token(
            self._valkey, build_id, context
        )
        carrier: dict[str, str] = {}
        propagate.inject(carrier)
        payload = ModelBuildJobPayload(
            execution_id=build_id,
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            session_id=session_id,
            request_context=request_context,
            traceparent=carrier.get("traceparent", ""),
            spec=spec,
        )
        # Written before the job exists, so status always finds the spec.
        await self._valkey.hset(
            f"exec:{build_id}", {_SPEC_FIELD: spec.model_dump_json()}
        )
        await ExecutionLifecycle.create_and_enqueue(
            self._valkey,
            build_id,
            execution_type=_EXECUTION_TYPE,
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            session_id=session_id,
            stream_key=JOB_STREAM,
            job_fields=job_fields(payload, token_ref),
        )

    async def _latest(self, execution_id: str | None, context: RequestContext) -> str:
        session_id = await self._session_of(execution_id, context)
        build_id = await self._valkey.get(
            self._latest_key(context.workspace_id, session_id)
        )
        if not build_id:
            raise BuildRequestError("No build has been submitted in this conversation.")
        return build_id

    async def _load(self, build_id: str, context: RequestContext) -> ExecutionLifecycle:
        try:
            lifecycle = await ExecutionLifecycle.from_hash(self._valkey, build_id)
        except KeyError:
            lifecycle = None
        if (
            lifecycle is None
            or lifecycle.workspace_id != context.workspace_id
            or lifecycle.raw_state.get("execution_type") != _EXECUTION_TYPE
        ):
            raise BuildRequestError(f"No build {build_id!r} in this workspace.")
        return lifecycle

    async def _settle_if_lost(
        self, lifecycle: ExecutionLifecycle
    ) -> ExecutionLifecycle:
        """Fail a running build whose worker is gone, so nothing waits on it.

        The hash is re-read after the lease check: a worker records its result
        before it drops its lease, so a build that finished in between is seen
        as finished rather than lost.
        """
        if lifecycle.status not in _WORKER_OWNED:
            return lifecycle
        if await is_leased(self._valkey, lifecycle.execution_id):
            return lifecycle
        lifecycle = await ExecutionLifecycle.from_hash(
            self._valkey, lifecycle.execution_id
        )
        if lifecycle.status not in _WORKER_OWNED:
            return lifecycle
        lost = BuildFailed(
            build_id=lifecycle.execution_id,
            stage=BuildStage.WORKER_LOST,
            error="The worker running this build stopped before it finished.",
            cluster=True,
        )
        await record_result(self._valkey, lifecycle, lost, duration_ms=0)
        await self._release_lock(lifecycle, lifecycle.execution_id)
        return await ExecutionLifecycle.from_hash(self._valkey, lifecycle.execution_id)

    async def _release_lock(self, lifecycle: ExecutionLifecycle, build_id: str) -> None:
        session_id = lifecycle.raw_state.get("session_id", "")
        lock = BuildSessionLock(self._valkey, lifecycle.workspace_id, session_id)
        await lock.release(build_id)

    @staticmethod
    def _latest_key(workspace_id: str, session_id: str) -> str:
        return _LATEST_KEY.format(workspace_id=workspace_id, session_id=session_id)

    @staticmethod
    def _to_status(lifecycle: ExecutionLifecycle) -> BuildStatus:
        state = lifecycle.raw_state
        raw_result = state.get(RESULT_FIELD)
        return BuildStatus(
            build_id=lifecycle.execution_id,
            status=lifecycle.status.value,
            result=_RESULT.validate_json(raw_result) if raw_result else None,
            spec=BuildSpec.model_validate_json(state[_SPEC_FIELD]),
        )


__all__ = ["BuildRequestError", "BuildService"]

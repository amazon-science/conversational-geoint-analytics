"""Rolls a capability back to an earlier version, without an LLM.

Nothing is reactivated: a version never changes, and a retired one cannot serve
again. A rollback instead rebuilds the earlier version as a new one. It deploys
the exact model that version served, with the same predictor code verified
against its recorded digest, registers the endpoint as a candidate that names
the version it restores, evaluates it on that version's holdout and publishes
it. Every step goes through the same roots tools a build uses, so publishing
enforces the same checks.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.domain.models.capability_rollback import CapabilityRollbackResult
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import MLNamespace
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway
    from fangorn.entmoot.domain.models.capability_rollback import (
        CapabilityRollbackJobPayload,
    )
    from fangorn.heartwood.utils.context import RequestContext

# Matches the build runner's per-call budget.
_CALL_TIMEOUT_S = 300.0
_POLL_INTERVAL_S = 10.0
# Only a version that served can be restored.
_RESTORABLE_STATES = frozenset({"active", "retired"})


class CapabilityRollbackError(Exception):
    """A rollback that could not be done; the message says why."""


class CapabilityRollbackCancelled(CapabilityRollbackError):
    """The rollback was cancelled before it published; nothing it made remains."""


def _stop_if(cancelled: Callable[[], bool], step: str) -> None:
    if cancelled():
        raise CapabilityRollbackCancelled(f"cancelled before {step}")


class _Target:
    """What a rollback needs from the version it restores."""

    def __init__(self, version: dict[str, Any]) -> None:
        self.number: int = version["version"]
        self.info: dict[str, Any] = version.get("info") or {}
        provenance = version.get("provenance") or {}
        artifacts = provenance.get("artifacts") or {}
        model = artifacts.get("model") or {}
        self.model_uri: str = model.get("model_uri") or ""
        # The KServe runtime Deploy served a bare model on, as Deploy recorded it.
        self.model_framework: str | None = model.get("framework")
        self.training: dict[str, Any] = provenance.get("training") or {}
        code = artifacts.get("code") or {}
        self.code_uri: str | None = code.get("uri")
        self.code_sha256: str | None = code.get("sha256")
        self.evaluation: dict[str, Any] = version.get("evaluation") or {}


def restorable(versions: list[dict[str, Any]], to_version: int) -> _Target:
    """The version to restore, if a rollback can rebuild it.

    Raises:
        CapabilityRollbackError: There is no such version, it never served, it
            has no evaluation to repeat, or it serves no trained model with a
            recorded training run. A version that serves only code is refused
            for that last reason: no holdout exists to evaluate it on, and
            publishing requires an evaluation.
    """
    version = next((v for v in versions if v.get("version") == to_version), None)
    if version is None:
        raise CapabilityRollbackError(f"there is no version {to_version}")
    state = version.get("state")
    if state not in _RESTORABLE_STATES:
        raise CapabilityRollbackError(
            f"version {to_version} is {state}; only a version that served (active "
            "or retired) can be restored"
        )
    target = _Target(version)
    if not target.model_uri or not target.training:
        raise CapabilityRollbackError(
            f"version {to_version} serves no trained model with a recorded "
            "training run, so it has no holdout to be evaluated on again; a "
            "version that serves only code cannot be rolled back"
        )
    if not target.evaluation.get("holdout_location") or not target.evaluation.get(
        "primary_metric"
    ):
        raise CapabilityRollbackError(
            f"version {to_version} has no evaluation to repeat on its holdout"
        )
    if target.code_uri and not target.code_sha256:
        raise CapabilityRollbackError(
            f"version {to_version} recorded its predictor code without a digest, "
            "so the code cannot be verified"
        )
    return target


def _framework(target: _Target) -> str | None:
    """The framework a bare model was deployed with; None when code serves it.

    Raises:
        CapabilityRollbackError: The version did not record one.
    """
    if target.code_uri:
        return None
    if target.model_framework:
        return target.model_framework
    raise CapabilityRollbackError(
        f"version {target.number} did not record the framework its model was "
        "served with, so it cannot be deployed again"
    )


def _refuse_breaking(target: _Target, registration: dict[str, Any]) -> None:
    """Stop before evaluating a candidate whose interface publish would refuse.

    Publishing refuses a breaking change against the active version, so a
    restored version whose interface differs that way could never serve.

    Raises:
        CapabilityRollbackError: The candidate's interface is a breaking change.
    """
    schema = registration.get("schema") or {}
    if schema.get("change") != "breaking":
        return
    reasons = "; ".join(schema.get("reasons") or []) or "interface changed"
    raise CapabilityRollbackError(
        f"version {target.number}'s interface differs from the active version's "
        f"({reasons}), so it cannot be restored"
    )


class CapabilityRollbackRunner:
    """Rebuilds an earlier capability version as a new, published version.

    Like the build runner, its tool calls block on a sync bridge to the event
    loop, so each rollback runs on a thread of its own. Its invoker carries no
    deny-list: it is the platform's own job, started by a workspace owner.

    Args:
        gateway: Tool gateway the calls go through.
        deploy_timeout_s: How long to wait for the new endpoint to become ready.
        poll_interval_s: Seconds between readiness checks.
    """

    def __init__(
        self,
        gateway: IToolGateway,
        *,
        deploy_timeout_s: float,
        poll_interval_s: float = _POLL_INTERVAL_S,
    ) -> None:
        self._gateway = gateway
        self._deploy_timeout_s = deploy_timeout_s
        self._poll_interval_s = poll_interval_s

    async def run(
        self,
        payload: CapabilityRollbackJobPayload,
        context: RequestContext,
        *,
        is_cancelled: Callable[[], Awaitable[bool]] | None = None,
    ) -> CapabilityRollbackResult:
        """Roll ``payload``'s capability back as ``context``'s principal.

        Args:
            payload: Which capability, which version, and why.
            context: The principal the rollback acts as.
            is_cancelled: Checked before the deploy, the registration and the
                publish, and while the endpoint starts; a cancelled rollback
                stops and deletes what it deployed.

        Returns:
            The new version and how it scored.

        Raises:
            CapabilityRollbackCancelled: It was cancelled before it published.
            CapabilityRollbackError: A step refused or failed. Anything deployed
                before it has been deleted.
        """
        loop = asyncio.get_running_loop()
        # Set when the awaiting task is cancelled, which leaves the rollback's
        # stored status untouched, so the thread stops without asking it.
        abandoned = threading.Event()

        def cancelled() -> bool:
            if abandoned.is_set():
                return True
            if is_cancelled is None:
                return False
            future = asyncio.run_coroutine_threadsafe(is_cancelled(), loop)
            return future.result(timeout=_CALL_TIMEOUT_S)

        invoker = SDKToolInvoker(
            self._gateway,
            loop,
            timeout=_CALL_TIMEOUT_S,
            request_context=context,
        )
        ml = MLNamespace(
            invoker,
            poll_interval_s=self._poll_interval_s,
            endpoint_ready_timeout_s=self._deploy_timeout_s,
            should_stop=cancelled,
        )
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rollback")
        try:
            return await loop.run_in_executor(
                pool, self._execute, ml, payload, cancelled
            )
        except asyncio.CancelledError:
            abandoned.set()
            raise
        finally:
            pool.shutdown(wait=False)

    def _execute(
        self,
        ml: MLNamespace,
        payload: CapabilityRollbackJobPayload,
        cancelled: Callable[[], bool],
    ) -> CapabilityRollbackResult:
        started = time.monotonic()
        name = payload.capability_name
        log = logger.bind(capability=name, to_version=payload.to_version)
        target = restorable(self._versions(ml, name), payload.to_version)
        framework = _framework(target)
        _stop_if(cancelled, "the deploy")
        log.info("Rollback: deploying the restored version's model")
        deployment = self._deploy(ml, name, target, framework)
        endpoint_name = deployment.get("endpoint_name")
        try:
            if not endpoint_name:
                raise CapabilityRollbackError("the deploy returned no endpoint")
            # Before the readiness check: a cancel stops the wait early.
            _stop_if(cancelled, "the registration")
            if not deployment.get("ready"):
                raise CapabilityRollbackError(
                    deployment.get("status_message")
                    or f"endpoint {endpoint_name} did not become ready"
                )
            log.info("Rollback: registering the candidate", endpoint=endpoint_name)
            registration = _register(ml, payload, target, deployment)
            version = registration["version"]
            _refuse_breaking(target, registration)
            log.info("Rollback: evaluating the candidate", version=version)
            evaluation = _evaluate(ml, name, version, target)["evaluation"]
            _stop_if(cancelled, "the publish")
            log.info("Rollback: publishing the candidate", version=version)
            published = ml.publish_version(name, version)
        except Exception as e:
            self._discard(ml, endpoint_name)
            if isinstance(e, CapabilityRollbackError):
                raise
            raise CapabilityRollbackError(str(e)) from e
        duration_ms = int((time.monotonic() - started) * 1000)
        log.info(
            "Rollback: published",
            version=version,
            endpoint=endpoint_name,
            duration_ms=duration_ms,
        )
        artifacts = deployment.get("artifacts") or {}
        return CapabilityRollbackResult(
            capability_name=name,
            rolled_back_from=target.number,
            version=version,
            endpoint_name=endpoint_name,
            model_uri=(artifacts.get("model") or {}).get("model_uri")
            or target.model_uri,
            code_sha256=(artifacts.get("code") or {}).get("sha256"),
            evaluation=evaluation,
            replaced_version=(published.get("replaced") or {}).get("version"),
            discoverable=bool(published.get("discoverable")),
            duration_ms=duration_ms,
        )

    @staticmethod
    def _versions(ml: MLNamespace, name: str) -> list[dict[str, Any]]:
        try:
            return ml.list_versions(name)
        except Exception as e:
            raise CapabilityRollbackError(str(e)) from e

    @staticmethod
    def _deploy(
        ml: MLNamespace, name: str, target: _Target, framework: str | None
    ) -> dict[str, Any]:
        """Deploy the exact model again, with its verified code if it had any."""
        info = target.info
        try:
            return ml.deploy(
                None,
                code_uri=target.code_uri,
                code_sha256=target.code_sha256,
                model_uri=target.model_uri,
                capability_name=name,
                input_schema=info.get("input_schema") or {},
                output_schema=info.get("output_schema") or {},
                sample_input=info.get("sample_input"),
                kind=info.get("kind"),
                # Predictor code serves the model itself, so no framework applies.
                **({"framework": framework} if framework else {}),
            )
        except Exception as e:
            # Deploy refuses before it creates anything, so nothing is left.
            raise CapabilityRollbackError(str(e)) from e

    @staticmethod
    def _discard(ml: MLNamespace, endpoint_name: str | None) -> None:
        """Delete the endpoint this rollback deployed, best-effort.

        Deleting a candidate's endpoint also fails the candidate. An endpoint
        that a published version serves is refused by roots, so this can never
        take down the version that serves.
        """
        if not endpoint_name:
            return
        try:
            ml.delete_endpoint(endpoint_name)
        except Exception:  # noqa: BLE001 — the reapers catch what this misses
            logger.warning(
                "A failed rollback left an endpoint behind", endpoint=endpoint_name
            )


def _register(
    ml: MLNamespace,
    payload: CapabilityRollbackJobPayload,
    target: _Target,
    deployment: dict[str, Any],
) -> dict[str, Any]:
    """Register the restored version as a candidate on the new endpoint.

    The deployment carries the model, schemas, kind and sample the restored
    version was deployed with again; the rest comes from what it registered.
    """
    info = target.info
    return ml.register_candidate(
        deployment,
        description=info.get("description", ""),
        instructions=info.get("instructions", ""),
        # The new endpoint's artifacts, and the training run of the model it
        # serves, which is the restored version's.
        provenance={
            "artifacts": deployment.get("artifacts") or {},
            "training": target.training,
        },
        input_schema=info.get("input_schema"),
        sample_input=info.get("sample_input"),
        eval_metrics=info.get("eval_metrics"),
        dataset_ids=info.get("dataset_ids") or [],
        rolled_back_from=target.number,
        rollback_reason=payload.reason,
    )


def _evaluate(
    ml: MLNamespace, name: str, version: int, target: _Target
) -> dict[str, Any]:
    """Evaluate the candidate on the restored version's holdout."""
    evaluation = target.evaluation
    return ml.evaluate_version(
        name,
        version,
        holdout_location=evaluation["holdout_location"],
        primary_metric=evaluation["primary_metric"],
        target=evaluation.get("target"),
    )


__all__ = [
    "CapabilityRollbackError",
    "CapabilityRollbackRunner",
    "restorable",
]

"""Delete InferenceServices no capability uses, once they are stuck or stale.

An endpoint with no capability holds a predictor pod nothing else frees: a build
that deployed and never registered, an eval that scored a deploy, or an endpoint
a retrain moved off and could not delete. The capability store is the record of
which endpoints are in use, so this runs here, and an endpoint a capability uses
is never deleted, however long it is unhealthy.

Publishing a candidate retires the version it replaces. That version's endpoint
counts as in use for a drain period, so calls already made to it finish, and is
deleted on the first sweep after it, however young.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.capabilities.clients.verifier import PREDICTOR_POD_LABEL
from fangorn.roots.mlops.training.clients._k8s_isvc import parse_k8s_time

if TYPE_CHECKING:
    from fangorn.roots.mlops.capabilities.clients.verifier import KServeEndpointVerifier
    from fangorn.roots.mlops.capabilities.store import CapabilitiesStore


class EndpointReaper:
    """Periodically deletes the InferenceServices :func:`reap_reason` selects.

    A sweep that cannot read the store or the cluster deletes nothing.

    Args:
        store: Says which endpoints capabilities use.
        verifier: Lists and deletes InferenceServices.
        interval_s: Seconds between sweeps.
        unhealthy_after: Age past which an unused endpoint that is not ready is
            deleted.
        unused_after: Age past which any unused endpoint is deleted.
        drain: How long the endpoint of a version a publish retired keeps
            serving before it is deleted.
        clock: The current time, as an aware datetime.
    """

    def __init__(
        self,
        store: CapabilitiesStore,
        verifier: KServeEndpointVerifier,
        *,
        interval_s: float,
        unhealthy_after: timedelta,
        unused_after: timedelta,
        drain: timedelta = timedelta(0),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._verifier = verifier
        self._interval_s = interval_s
        self._unhealthy_after = unhealthy_after
        self._unused_after = unused_after
        self._drain = drain
        self._clock = clock
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Sweep every ``interval_s``, starting one interval from now."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """Stop sweeping."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def sweep(self) -> list[str]:
        """Delete every endpoint :func:`reap_reason` selects, once.

        Returns:
            The names of the InferenceServices deleted.
        """
        try:
            in_use = await self._store.endpoints_in_use(drain=self._drain)
            drained = await self._store.drained_endpoints(
                drain=self._drain, within=self._unused_after
            )
            isvcs = await self._verifier.list_managed_inference_services()
            pods = await self._verifier.list_predictor_pods()
        except Exception as e:  # noqa: BLE001 — a sweep never stops the loop
            logger.warning("Endpoint reaper skipped a sweep", error=str(e))
            return []

        pods_by_isvc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for pod in pods:
            labels = (pod.get("metadata") or {}).get("labels") or {}
            if owner := labels.get(PREDICTOR_POD_LABEL):
                pods_by_isvc[owner].append(pod)

        now = self._clock()
        reasons = {
            name: reason
            for isvc in isvcs
            if (name := (isvc.get("metadata") or {}).get("name"))
            and (
                reason := reap_reason(
                    isvc,
                    pods_by_isvc[name],
                    in_use=in_use,
                    drained=drained,
                    now=now,
                    unhealthy_after=self._unhealthy_after,
                    unused_after=self._unused_after,
                )
            )
        }
        if not reasons:
            return []
        try:
            # A capability registered while the cluster was read keeps its
            # endpoint.
            in_use = await self._store.endpoints_in_use(drain=self._drain)
        except Exception as e:  # noqa: BLE001
            logger.warning("Endpoint reaper skipped a sweep", error=str(e))
            return []

        deleted = []
        for name, reason in reasons.items():
            if name in in_use:
                continue
            try:
                await self._verifier.reap_inference_service(name)
            except Exception as e:  # noqa: BLE001 — the next sweep retries it
                logger.warning(
                    "Endpoint reaper could not delete an endpoint",
                    endpoint=name,
                    error=str(e),
                )
                continue
            logger.info(
                "Endpoint reaper deleted an unused endpoint",
                endpoint=name,
                reason=reason,
            )
            deleted.append(name)
        return deleted

    async def _loop(self) -> None:
        # Nothing else frees an unused endpoint, so one bad sweep must cost one
        # sweep, not the loop.
        while True:
            await asyncio.sleep(self._interval_s)
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — logged; the next sweep runs
                logger.exception("Endpoint reaper sweep failed")


def reap_reason(
    isvc: dict[str, Any],
    pods: list[dict[str, Any]],
    *,
    in_use: set[str],
    drained: Mapping[str, datetime] = MappingProxyType({}),
    now: datetime,
    unhealthy_after: timedelta,
    unused_after: timedelta,
) -> str | None:
    """Why an InferenceService should be deleted, or None to keep it.

    An endpoint a capability uses is always kept. An unused one is deleted once
    its version's drain ended, once it is older than ``unused_after``, or once
    it is older than
    ``unhealthy_after`` and neither Ready nor served by a ready predictor pod: a
    deploy that never came up, or one whose pods are gone. A ready pod behind a
    not-Ready InferenceService is a reconcile in progress, not a stuck endpoint.
    An unused one already being deleted is deleted again, which clears a
    finalizer that has wedged its delete.

    Args:
        isvc: The InferenceService object.
        pods: Its predictor pods.
        in_use: Endpoints capabilities use.
        drained: Endpoints of retired versions whose drain has ended, with when
            the version was retired. Only an InferenceService created by then is
            the retired version's; a newer one under that name is a new deploy.
        now: The time to measure its age against.
        unhealthy_after: Age past which a not-ready unused endpoint is deleted.
        unused_after: Age past which any unused endpoint is deleted.

    Returns:
        The reason to delete it, or None.
    """
    metadata = isvc.get("metadata") or {}
    if metadata.get("name") in in_use:
        return None
    if metadata.get("deletionTimestamp"):
        return "its delete has not finished"
    created = parse_k8s_time(metadata.get("creationTimestamp"))
    if created is None:
        return None
    retired_at = drained.get(metadata.get("name") or "")
    if retired_at is not None and created <= retired_at:
        return "the version it served was replaced and its drain has ended"
    age = now - created
    minutes = int(age.total_seconds() // 60)
    if age >= unused_after:
        return f"no capability has used it in its {minutes} minutes"
    if age < unhealthy_after or _isvc_ready(isvc) or any(map(_pod_ready, pods)):
        return None
    return f"no capability uses it and it is not ready after {minutes} minutes"


def _isvc_ready(isvc: dict[str, Any]) -> bool:
    conditions = (isvc.get("status") or {}).get("conditions") or []
    return any(
        c.get("type") == "Ready" and c.get("status") == "True" for c in conditions
    )


def _pod_ready(pod: dict[str, Any]) -> bool:
    status = pod.get("status") or {}
    containers = status.get("containerStatuses") or []
    return (
        status.get("phase") == "Running"
        and bool(containers)
        and all(c.get("ready") for c in containers)
    )


__all__ = ["EndpointReaper", "reap_reason"]

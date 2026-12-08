"""Tests for the endpoint reaper: unused InferenceServices go, used ones never do."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.mlops.capabilities.endpoint_reaper import EndpointReaper, reap_reason

NOW = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
UNHEALTHY_AFTER = timedelta(minutes=30)
UNUSED_AFTER = timedelta(hours=24)
DRAIN = timedelta(minutes=10)


def _isvc(name: str, age: timedelta, *, ready: bool) -> dict:
    created = (NOW - age).isoformat().replace("+00:00", "Z")
    return {
        "metadata": {"name": name, "creationTimestamp": created},
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]
        },
    }


def _pod(isvc: str, *, phase: str = "Running", ready: bool = True) -> dict:
    return {
        "metadata": {"labels": {"serving.kserve.io/inferenceservice": isvc}},
        "status": {"phase": phase, "containerStatuses": [{"ready": ready}]},
    }


def _reason(
    isvc: dict,
    pods: list[dict] | None = None,
    in_use=frozenset(),
    drained: dict | None = None,
) -> str:
    return reap_reason(
        isvc,
        pods or [],
        in_use=set(in_use),
        drained=dict(drained or {}),
        now=NOW,
        unhealthy_after=UNHEALTHY_AFTER,
        unused_after=UNUSED_AFTER,
    )


def _reaper(
    isvcs: list[dict],
    pods: list[dict],
    in_use: list[set[str]],
    drained: dict | None = None,
):
    store = MagicMock(
        endpoints_in_use=AsyncMock(side_effect=in_use),
        drained_endpoints=AsyncMock(return_value=drained or {}),
    )
    verifier = MagicMock(
        list_managed_inference_services=AsyncMock(return_value=isvcs),
        list_predictor_pods=AsyncMock(return_value=pods),
        reap_inference_service=AsyncMock(return_value=True),
    )
    reaper = EndpointReaper(
        store,
        verifier,
        interval_s=600.0,
        unhealthy_after=UNHEALTHY_AFTER,
        unused_after=UNUSED_AFTER,
        drain=DRAIN,
        clock=lambda: NOW,
    )
    return reaper, verifier


class TestReapReason:
    @pytest.mark.parametrize(
        ("ready", "pods"),
        [(False, []), (True, [_pod("ep")])],
        ids=["unhealthy", "healthy"],
    )
    def test_an_endpoint_a_capability_uses_is_never_reaped(self, ready, pods):
        isvc = _isvc("ep", timedelta(hours=48), ready=ready)

        assert _reason(isvc, pods, in_use={"ep"}) is None

    @pytest.mark.parametrize(
        ("age", "ready", "pods", "reaped"),
        [
            (timedelta(minutes=10), False, [], False),
            (timedelta(minutes=45), False, [], True),
            (timedelta(minutes=45), False, [_pod("ep", phase="Pending")], True),
            (timedelta(minutes=45), False, [_pod("ep", ready=False)], True),
            (timedelta(minutes=45), False, [_pod("ep")], False),
            (timedelta(hours=2), True, [_pod("ep")], False),
            (timedelta(hours=25), True, [_pod("ep")], True),
        ],
        ids=[
            "too-young",
            "not-ready-no-pods",
            "not-ready-pending-pod",
            "not-ready-unready-pod",
            "not-ready-but-a-pod-serves",
            "ready-under-a-day",
            "ready-past-a-day",
        ],
    )
    def test_an_unused_endpoint_goes_once_stuck_or_stale(
        self, age, ready, pods, reaped
    ):
        assert (_reason(_isvc("ep", age, ready=ready), pods) is not None) is reaped

    @pytest.mark.parametrize(("in_use", "reaped"), [(set(), True), ({"ep"}, False)])
    def test_an_unused_endpoint_still_terminating_is_deleted_again(
        self, in_use, reaped
    ):
        isvc = _isvc("ep", timedelta(minutes=1), ready=True)
        isvc["metadata"]["deletionTimestamp"] = "2026-11-07T11:59:00Z"

        assert (_reason(isvc, in_use=in_use) is not None) is reaped

    def test_an_endpoint_without_a_creation_time_is_kept(self):
        isvc = {"metadata": {"name": "ep"}, "status": {}}

        assert _reason(isvc) is None

    @pytest.mark.parametrize(("in_use", "reaped"), [(set(), True), ({"ep"}, False)])
    def test_a_drained_endpoint_goes_however_young_unless_used(self, in_use, reaped):
        isvc = _isvc("ep", timedelta(minutes=5), ready=True)

        reason = _reason(
            isvc,
            [_pod("ep")],
            in_use=in_use,
            drained={"ep": NOW - timedelta(minutes=1)},
        )

        assert (reason is not None) is reaped

    def test_a_new_deploy_under_a_retired_name_is_not_drained(self):
        """Created after its name's version was retired: not that version's."""
        isvc = _isvc("ep", timedelta(minutes=1), ready=True)

        reason = _reason(isvc, [_pod("ep")], drained={"ep": NOW - timedelta(minutes=2)})

        assert reason is None


class TestSweep:
    @pytest.mark.asyncio
    async def test_deletes_only_the_unused_endpoints_it_selects(self):
        isvcs = [
            _isvc("stuck", timedelta(hours=1), ready=False),
            _isvc("live", timedelta(hours=1), ready=False),
            _isvc("young", timedelta(minutes=5), ready=False),
        ]
        reaper, verifier = _reaper(isvcs, [], in_use=[{"live"}, {"live"}])

        assert await reaper.sweep() == ["stuck"]
        verifier.reap_inference_service.assert_awaited_once_with("stuck")

    @pytest.mark.asyncio
    async def test_an_endpoint_registered_during_the_sweep_is_kept(self):
        isvcs = [_isvc("ep", timedelta(hours=1), ready=False)]
        reaper, verifier = _reaper(isvcs, [], in_use=[set(), {"ep"}])

        assert await reaper.sweep() == []
        verifier.reap_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failing",
        ["store", "inference-services", "pods"],
    )
    async def test_a_sweep_that_cannot_read_deletes_nothing(self, failing):
        isvcs = [_isvc("stuck", timedelta(hours=1), ready=False)]
        reaper, verifier = _reaper(isvcs, [], in_use=[set(), set()])
        error = httpx.ConnectError("no API server")
        if failing == "store":
            reaper._store.endpoints_in_use = AsyncMock(side_effect=error)
        elif failing == "inference-services":
            verifier.list_managed_inference_services = AsyncMock(side_effect=error)
        else:
            verifier.list_predictor_pods = AsyncMock(side_effect=error)

        assert await reaper.sweep() == []
        verifier.reap_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_delete_does_not_stop_the_others(self):
        isvcs = [
            _isvc("first", timedelta(hours=1), ready=False),
            _isvc("second", timedelta(hours=1), ready=False),
        ]
        reaper, verifier = _reaper(isvcs, [], in_use=[set(), set()])
        verifier.reap_inference_service = AsyncMock(
            side_effect=[httpx.ConnectError("no API server"), True]
        )

        assert await reaper.sweep() == ["second"]

    @pytest.mark.asyncio
    async def test_asks_the_store_with_the_drain_and_deletes_drained_endpoints(
        self,
    ):
        isvcs = [
            _isvc("replaced", timedelta(minutes=5), ready=True),
            _isvc("draining", timedelta(minutes=5), ready=True),
        ]
        reaper, verifier = _reaper(
            isvcs,
            [_pod("replaced"), _pod("draining")],
            in_use=[{"draining"}, {"draining"}],
            drained={"replaced": NOW},
        )

        assert await reaper.sweep() == ["replaced"]
        for call in reaper._store.endpoints_in_use.await_args_list:
            assert call.kwargs == {"drain": DRAIN}
        reaper._store.drained_endpoints.assert_awaited_once_with(
            drain=DRAIN, within=UNUSED_AFTER
        )


class TestLoop:
    @pytest.mark.asyncio
    async def test_sweeps_on_its_interval_until_stopped(self):
        reaper, _ = _reaper([], [], in_use=[])
        reaper._interval_s = 0.01
        reaper.sweep = AsyncMock(return_value=[])

        reaper.start()
        await asyncio.sleep(0.05)
        await reaper.stop()
        sweeps = reaper.sweep.await_count
        await asyncio.sleep(0.03)

        assert sweeps >= 1
        assert reaper.sweep.await_count == sweeps

    @pytest.mark.asyncio
    async def test_a_sweep_that_raises_does_not_stop_the_loop(self):
        reaper, _ = _reaper([], [], in_use=[])
        reaper._interval_s = 0.01
        reaper.sweep = AsyncMock(side_effect=[TypeError("bad timestamp"), [], []])

        reaper.start()
        for _ in range(200):
            if reaper.sweep.await_count >= 2:
                break
            await asyncio.sleep(0.01)
        running = not reaper._task.done()
        await reaper.stop()

        assert running
        assert reaper.sweep.await_count >= 2

"""Tests for the shared InferenceService list and delete calls."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.mlops.training.clients._k8s_isvc import (
    WEDGED_AFTER,
    delete_isvc,
    list_managed_isvcs,
)

_NAME = "mlops-serve-x-abc123"


def _response(status: int, body: dict | None = None) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=body or {})
    return resp


def _client(*, delete: int, after: MagicMock | None = None) -> MagicMock:
    http = MagicMock()
    http.delete = AsyncMock(return_value=_response(delete))
    http.get = AsyncMock(return_value=after or _response(404))
    http.patch = AsyncMock(return_value=_response(200))
    return http


def _terminating(since: timedelta) -> MagicMock:
    """The object a GET returns while KServe's finalizer holds a delete open."""
    started = (datetime.now(UTC) - since).isoformat().replace("+00:00", "Z")
    return _response(
        200,
        {
            "metadata": {
                "deletionTimestamp": started,
                "finalizers": ["inferenceservice.finalizers"],
            }
        },
    )


class TestDeleteIsvc:
    """A delete survives KServe's finalizer wedge. KServe holds a finalizer on
    every InferenceService and removes it shortly after a delete; when its
    webhook rejects that, the object sticks in Terminating, so a delete that
    finds it terminating past WEDGED_AFTER clears the finalizers."""

    @pytest.mark.parametrize(
        "terminating_for",
        [None, timedelta(seconds=1)],
        ids=["gone-at-once", "controller-still-finishing"],
    )
    async def test_a_delete_in_progress_is_left_to_kserve(self, terminating_for):
        # Built here, not in the parametrize list: that is evaluated at
        # collection, and the suite can take longer than WEDGED_AFTER to get here.
        after = (
            _response(404) if terminating_for is None else _terminating(terminating_for)
        )
        http = _client(delete=200, after=after)

        assert await delete_isvc(http, "fangorn-mlops", _NAME) is True
        http.patch.assert_not_awaited()

    async def test_a_delete_stuck_past_the_grace_period_clears_the_finalizers(self):
        stuck = _terminating(WEDGED_AFTER + timedelta(minutes=1))
        http = _client(delete=200, after=stuck)

        assert await delete_isvc(http, "fangorn-mlops", _NAME) is True

        _, kwargs = http.patch.await_args
        assert b'"finalizers":[]' in kwargs["content"]
        assert kwargs["headers"]["Content-Type"] == "application/merge-patch+json"

    async def test_an_absent_isvc_is_not_inspected(self):
        http = _client(delete=404)

        assert await delete_isvc(http, "fangorn-mlops", _NAME) is False
        http.get.assert_not_awaited()
        http.patch.assert_not_awaited()


class TestListManagedIsvcs:
    async def test_selects_the_platforms_and_optionally_one_workspaces(self):
        http = MagicMock()
        http.get = AsyncMock(return_value=_response(200, {"items": [], "metadata": {}}))

        await list_managed_isvcs(http, "fangorn-mlops")
        await list_managed_isvcs(http, "fangorn-mlops", workspace_id="ws-a")

        selectors = [
            c.kwargs["params"]["labelSelector"] for c in http.get.await_args_list
        ]
        assert selectors == [
            "app.kubernetes.io/managed-by=fangorn-mlops",
            "app.kubernetes.io/managed-by=fangorn-mlops,fangorn.mlops/workspace-id=ws-a",
        ]

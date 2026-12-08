"""Scoped-storage load test: many workspaces reading their own data.

With ``FANGORN_STORAGE_SCOPED_CREDENTIALS`` on, every read of workspace data
signs with a reader-role session for that workspace. Sessions are cached
per workspace in each server process, so cost grows with the number of
*workspaces* a process serves, not the number of users: each new workspace on a
process costs one ``sts:AssumeRole`` on its first read, and again about every
48 minutes (80% of the 1h session).

This test spreads reads across many workspaces so that cost shows up:

- **Setup** creates ``LOADTEST_WORKSPACES`` team workspaces as the analyst
  and seeds one small dataset in each.
- **Users** read ``/data``, ``/data/arrow`` and ``/schema`` from a workspace
  picked with a skewed (Zipf-like) spread: a few hot workspaces and a long
  tail, like real use. ``ColdSweep`` walks every workspace in turn so each one
  takes its first-read path at least once per process.
- **Cleanup** deletes the datasets and archives the workspaces.

What to watch:

- Locust latency per request name (``[scoped] ...``); the ``cold`` names are
  the first read of a workspace from this locust process. A server process may
  still have it cached, so treat ``cold`` as an upper bound on first-read cost.
- 503s: ``ScopedStorageUnavailableError`` (AssumeRole refused or throttled).
- AssumeRole volume and throttling, from CloudTrail afterwards::

    aws cloudtrail lookup-events --start-time <run start> \\
        --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRole \\
        --query "Events[?contains(CloudTrailEvent, 'workspace-reader')]"

Run against a review slot with the flag on (the gateway URL and Cognito env
come from the slot, as for the other load tests)::

    LOADTEST_WORKSPACES=200 uv run locust \\
        -f packages/tests/loadtest/scoped_storage_locustfile.py \\
        --headless -u 40 -r 4 -t 10m --host https://<review-gateway>
"""

from __future__ import annotations

import logging
import os
import random
import sys
import uuid

import requests
from locust import HttpUser, between, events, tag, task

sys.path.insert(0, os.path.dirname(__file__))
from auth import get_auth_context
from seed import cleanup_datasets, seed_datasets

logger = logging.getLogger(__name__)

XYLEM_API = "/xylem/api/v1"
WARDEN_API = "/warden/api/v1"
WORKSPACE_HEADER = "X-Fangorn-Workspace"

# Zipf exponent for picking a workspace: ~1.1 puts roughly half the reads on
# the top 10% of workspaces and leaves a long tail.
ZIPF_S = 1.1

_state: dict = {"ready": False, "workspaces": [], "seen": set()}


def _create_workspace(host: str, headers: dict[str, str], name: str) -> str:
    resp = requests.post(
        f"{host}{WARDEN_API}/workspaces",
        json={"name": name, "workspace_type": "team"},
        headers=headers,
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["workspace"]["id"]


def _archive_workspace(host: str, headers: dict[str, str], workspace_id: str) -> None:
    try:
        requests.delete(
            f"{host}{WARDEN_API}/workspaces/{workspace_id}",
            headers=headers,
            timeout=30,
        )
    except requests.RequestException:
        logger.warning(f"Could not archive {workspace_id}")


def _headers_for(base: dict[str, str], workspace_id: str) -> dict[str, str]:
    return {**base, WORKSPACE_HEADER: workspace_id}


def _zipf_weights(n: int) -> list[float]:
    return [1.0 / (rank**ZIPF_S) for rank in range(1, n + 1)]


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    """Create the workspaces and seed one dataset in each."""
    host = environment.host or os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
    count = int(os.getenv("LOADTEST_WORKSPACES", "50"))
    rows = int(os.getenv("LOADTEST_ROWS", "2000"))
    run = uuid.uuid4().hex[:6]
    try:
        _token, _home, headers = get_auth_context(host)
        _state.update(host=host, headers=headers)
        for i in range(count):
            workspace_id = _create_workspace(host, headers, f"loadtest-{run}-{i}")
            ws_headers = _headers_for(headers, workspace_id)
            seeds = seed_datasets(host, ws_headers, count=1, row_counts=(rows,))
            _state["workspaces"].append({"id": workspace_id, "dataset": seeds[0]})
            logger.info(f"Workspace [{i + 1}/{count}] {workspace_id} seeded")
        # Shuffle so rank (hotness) is unrelated to creation order.
        random.shuffle(_state["workspaces"])
        _state["weights"] = _zipf_weights(len(_state["workspaces"]))
        _state["ready"] = True
    except Exception:
        logger.exception("Setup failed; users will not run")


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    """Delete the datasets, then archive the workspaces."""
    host, headers = _state.get("host", ""), _state.get("headers", {})
    for ws in _state["workspaces"]:
        ws_headers = _headers_for(headers, ws["id"])
        cleanup_datasets(host, ws_headers, [ws["dataset"]])
        _archive_workspace(host, headers, ws["id"])
    logger.info(f"Cleaned up {len(_state['workspaces'])} workspaces")


def _read(user: HttpUser, ws: dict, kind: str) -> None:
    """Read one workspace's dataset three ways, labelled cold or warm."""
    temperature = "warm" if ws["id"] in _state["seen"] else "cold"
    _state["seen"].add(ws["id"])
    headers = {WORKSPACE_HEADER: ws["id"]}
    dataset_id = ws["dataset"]["id"]
    for path, params in (
        (f"{XYLEM_API}/datasets/{dataset_id}/schema", None),
        (f"{XYLEM_API}/datasets/{dataset_id}/data", {"limit": 100}),
        (f"{XYLEM_API}/datasets/{dataset_id}/data/arrow", {"limit": 500}),
    ):
        endpoint = path.rsplit("/", 1)[-1]
        user.client.get(
            path,
            params=params,
            headers=headers,
            name=f"[scoped] {kind} {temperature} {endpoint}",
        )


class SkewedReader(HttpUser):
    """Reads from a workspace chosen with a Zipf-like spread."""

    weight = 4
    wait_time = between(0.5, 2.0)

    def on_start(self):
        if not _state["ready"]:
            raise StopIteration("Setup failed")
        self.client.headers.update(_state["headers"])

    @tag("skewed")
    @task
    def read_one(self):
        ws = random.choices(_state["workspaces"], weights=_state["weights"])[0]
        _read(self, ws, "skewed")


class ColdSweep(HttpUser):
    """Walks every workspace in turn so each takes its first-read path."""

    weight = 1
    wait_time = between(0.2, 1.0)

    def on_start(self):
        if not _state["ready"]:
            raise StopIteration("Setup failed")
        self.client.headers.update(_state["headers"])
        self._order = random.sample(_state["workspaces"], len(_state["workspaces"]))
        self._next = 0

    @tag("sweep")
    @task
    def read_next(self):
        ws = self._order[self._next % len(self._order)]
        self._next += 1
        _read(self, ws, "sweep")

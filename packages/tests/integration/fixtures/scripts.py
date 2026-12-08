"""Saved-script helpers shared by the component and capability suites.

A no-LLM path that persists a flat, known-good ``script`` row and a couple of
teardown helpers. Used by the deterministic execution/alert tests, which run a
real script whose body declares alert state via the ``alerts`` SDK namespace —
without depending on ``CreatePlan`` generation quality (which is gone) or on the
chat agent's nondeterministic authoring (which belongs in the judged ``flows/``
tier).

The script body is frozen to the reliable ``usa_wildfires`` source: the aspen
suite standardized on it because it executes clean and produces a spatial
dataset, and it kept passing while the external ESRI ``NWSWatchesWarnings``
service was returning HTTP 400 (an outage there used to flake every test that
executed a plan). ``test_script_execution.py`` uses the same
``data.sources.usa_wildfires(where="1=1")`` idiom — it's the proven-good call.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import uuid4

import httpx
import pytest

_log = logging.getLogger(__name__)

_CAS_RETRIES = 3


async def _send_retrying_cas(
    send: Callable[[], Awaitable[httpx.Response]], what: str
) -> httpx.Response | None:
    """Issue ``send`` (builds one request), retrying on a 409 CAS loss.

    Schedule writes (PATCH schedule, DELETE script) compare-and-swap on the row's
    ``updated_at``; a scheduled run finalizing mid-teardown bumps it, so the write
    loses the swap and returns 409. The server re-reads the token each call, so a
    retry after the racing write lands.

    Never raises — teardown must not fail a green test — so a transport error is
    logged and ``None`` returned. Otherwise returns the last response (a 409 that
    survived every retry included) for the caller to inspect.
    """
    resp: httpx.Response | None = None
    for attempt in range(_CAS_RETRIES):
        try:
            resp = await send()
        except Exception as e:  # noqa: BLE001 - teardown must not fail the test
            _log.warning("Teardown %s attempt %d failed: %s", what, attempt + 1, e)
            return None
        if resp.status_code != 409:
            break
    return resp


# SDK namespaces a saved script may use. MUST match ``DEFAULT_SDK_SCOPES`` in
# ``src/entmoot/fangorn/entmoot/application/local_tools.py`` exactly — which is chat's
# exposed set (no ``ml``: chat can't author it; plus ``capabilities`` and
# ``alerts``). ``scripts`` is deliberately excluded there (recursion/self-DDOS
# guard), so it is excluded here too. A deterministic test script must run with
# the same sandbox surface a SaveScript-authored one gets, or it would pass/fail
# differently from the real path. (Hardcoded rather than imported: the
# integration suite must not take a build-time dep on the roots package.)
# Mirrors entmoot's SANDBOX_SDK_VERSION. Hardcoded, like DEFAULT_SDK_SCOPES below:
# the integration suite must not take a build-time dep on the entmoot package.
SANDBOX_SDK_VERSION = "0.1.0"

DEFAULT_SDK_SCOPES = [
    "workspace",
    "data",
    "capabilities",
    "analytics",
    "geo",
    "spatial",
    "artifacts",
    "alerts",
    "tools",
]

# A deterministic single-CODE-body script: fetch the reliable wildfires source
# and return it as the script's output (the trailing bare expression). Runs clean
# and persists an output dataset — everything the execution/alert tests need,
# with no generation step to re-roll and no guessed SQL table name.
DETERMINISTIC_SCRIPT_CODE = 'fires = data.sources.usa_wildfires(where="1=1")\nfires'


@pytest.fixture
async def script_sweeper(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    xylem_url: str,
    workspace_id: str,
) -> AsyncIterator[list[str]]:
    """Collect script/output ids and delete them after each integration test.

    Teardown disables each script's schedule before deleting it (scripts are
    entmoot's, datasets stay xylem's), then verifies no script survived with a
    live schedule. A surviving enabled every-minute cron is the worker-pool
    starvation mode, so the check fails the teardown rather than logging — a
    logged warning is discarded on a passing test (no ``log_cli``).
    """
    ids: list[str] = []
    yield ids
    script_ids = [item for item in ids if item.startswith("script-")]
    dataset_ids = [item for item in ids if not item.startswith("script-")]
    for script_id in script_ids:
        await disable_script_schedule(
            authenticated_client,
            entmoot_url,
            workspace_id,
            script_id,
        )
    await delete_scripts(
        authenticated_client,
        entmoot_url,
        workspace_id,
        script_ids,
    )
    await delete_datasets(
        authenticated_client,
        xylem_url,
        workspace_id,
        dataset_ids,
    )
    leaked = await verify_scripts_gone(
        authenticated_client, entmoot_url, workspace_id, script_ids
    )
    if leaked:
        pytest.fail(
            f"Teardown leaked scripts with a live schedule: {leaked}. The "
            "unschedule/delete CAS was lost past its retries — an every-minute "
            "cron now fires unattended in the shared workspace."
        )


@pytest.fixture
async def alert_sweeper(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
) -> AsyncIterator[list[str]]:
    """Collect alert (monitor) ids and delete them after each test.

    Deleting a script does NOT cascade to its monitors, so a monitor created by
    an alarm-declaring run must be torn down explicitly. This teardown runs after
    ``yield`` regardless of how the test body exits, so a failing assertion (the
    alert tests are ``flaky(reruns=2)`` against a live source) can't leak an
    alarming monitor into the shared workspace — where it would grow every other
    caller's ``GET /alerts`` and ``/alerts/feed``. Append an id right after the
    monitor is created; teardown is best-effort per id.
    """
    ids: list[str] = []
    yield ids
    for alert_id in ids:
        try:
            await authenticated_client.delete(
                f"{entmoot_url}/alerts/{alert_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            )
        except Exception:  # noqa: BLE001 — teardown is best-effort
            pass


async def list_all_script_summaries(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    *,
    max_pages: int = 40,
) -> list[dict]:
    """Every script summary in the workspace, walking the cursor to the end.

    ``GET /scripts`` caps ``limit`` at 100 (``le=100``) and orders
    ``last_run_at DESC NULLS LAST, name ASC`` — most-recently-run first, never-run
    last by name. A freshly-saved script has ``last_run_at IS NULL``, so it sorts
    into the TAIL, and one page cannot be assumed to contain it: the shared review
    analyst workspace held 240 scripts (157 never-run) when this helper was added,
    so the ~100-row window was filled by already-run rows plus the alphabetically
    earliest never-run names. That is why ``california-wildfires`` was found while
    ``scheduled-quakes`` / ``seattle-fire-stations`` were not — a pure artifact of
    the leading letter, and the reason those failures were deterministic rather
    than flaky (they survived all 3 reruns).

    Note that ``offset`` is NOT a parameter of this endpoint — it takes an opaque
    ``cursor``. Passing ``offset=0`` (as these tests used to) is silently ignored
    by FastAPI, so it never paginated at all.

    Prefer this over a bare ``limit=100`` for any "my script is in the listing"
    assertion. Where a test only needs the stored row rather than the list
    projection, ``GET /scripts/{id}`` is cheaper and has no pagination exposure at
    all; this helper exists for the assertions that are genuinely ABOUT the
    summary projection (schedule state present, credentials absent, exactly-one
    row after a re-save).

    ``max_pages`` bounds the walk so a pagination bug loops finitely instead of
    hanging the suite; overrunning it fails loudly rather than returning a
    truncated list that would make a membership assert read as a missing script.
    """
    items: list[dict] = []
    cursor: str | None = None
    for _ in range(max_pages):
        params: dict[str, object] = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        resp = await client.get(
            f"{entmoot_url}/scripts",
            headers={"X-Fangorn-Workspace": workspace_id},
            params=params,
            timeout=30.0,
        )
        assert resp.status_code == 200, (
            f"List scripts failed: {resp.status_code} {resp.text}"
        )
        body = resp.json()
        items.extend(body.get("items", []))
        cursor = body.get("next_cursor")
        if not body.get("has_more") or not cursor:
            return items
    raise AssertionError(
        f"script listing did not terminate within {max_pages} pages "
        f"({len(items)} rows collected) — suspect a pagination bug rather than a "
        f"workspace this large"
    )


def output_dataset_ids(events: list) -> list[str]:
    """Collect the dataset ids a script execution produced, from its events.

    A completed run reports the datasets it persisted as ``output_refs`` on the
    terminal ``response_end`` (the ScriptExecutor harvests them from the call
    log). Tests must delete these alongside the script or they accumulate in the
    shared workspace and flake sibling tests that list/count datasets. The
    outputs ARE still datasets, so this helper (and ``delete_datasets`` below) is
    unchanged by the flat-script switch. The ids keep the order the run created
    them in, so the last is what the script produced last.
    """
    ids: dict[str, None] = {}
    for raw in events:
        ev = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(ev, dict) or ev.get("type") != "response_end":
            continue
        md = ev.get("metadata") or {}
        for ref in md.get("output_refs") or []:
            rid = ref.get("id") if isinstance(ref, dict) else ref
            if isinstance(rid, str):
                ids[rid] = None
    return list(ids)


async def _delete_all(
    client: httpx.AsyncClient,
    base_url: str,
    workspace_id: str,
    ids: list[str],
) -> None:
    """Best-effort concurrent DELETE of every id under ``base_url``.

    Concurrent rather than sequential: teardown runs after EVERY test, and an
    every-minute cron leaves several output datasets per script, so a serial
    sweep turned cleanup into a per-test tax with no assertion to show for it.
    Best-effort — never raises in teardown — but a failure is LOGGED, not
    swallowed silently: a script DELETE is CAS'd on ``updated_at``, so a failing
    scheduled run finalizing between the server's read and its write returns 409
    and leaves the row (and any enabled cron on it) alive. A silent swallow there
    is exactly the every-minute-cron starvation leak, so make it visible.
    """

    async def _one(resource_id: str) -> None:
        resp = await _send_retrying_cas(
            lambda: client.delete(
                f"{base_url}/{resource_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            ),
            f"DELETE {base_url}/{resource_id}",
        )
        # 404 = already gone (fine). Anything else non-2xx (notably a 409 that
        # outlived the retries) means the resource may still exist — surface it.
        if resp is not None and resp.status_code not in (200, 202, 204, 404):
            _log.warning(
                "Teardown DELETE %s/%s returned %s; resource may leak",
                base_url,
                resource_id,
                resp.status_code,
            )

    await asyncio.gather(*(_one(i) for i in ids))


async def delete_datasets(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str, dataset_ids: list[str]
) -> None:
    """Best-effort delete of datasets created by a test (no leaks)."""
    await _delete_all(client, f"{xylem_url}/datasets", workspace_id, dataset_ids)


async def delete_scripts(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_ids: list[str],
) -> None:
    """Best-effort delete of scripts created by a test (no leaks).

    Scripts are flat rows, not datasets, so they're removed via the scripts
    endpoint (``DELETE /scripts/{id}``) — deleting them off ``/datasets/{id}``
    (as the old plan-dataset teardown did) would silently 404 and leak the row.
    """
    await _delete_all(client, f"{entmoot_url}/scripts", workspace_id, script_ids)


async def disable_script_schedule(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_id: str,
) -> None:
    """Best-effort turn a script's schedule OFF so it stops firing.

    A scheduled run's authority is DERIVED from the schedule owner's live
    workspace membership at run time — there is no persisted grant to revoke.
    Teardown therefore just needs
    the schedule DISABLED, which is the unschedule path: PATCH
    ``/scripts/{id}/schedule`` with a null cron clears the cron and flips
    ``schedule_enabled`` false, so the scheduler stops submitting it. Must run
    BEFORE the script is deleted, or an every-minute cron keeps firing a
    now-missing script.

    Idempotent and best-effort: a 404 (never scheduled / already gone) is fine,
    and it never fails a green test. The PATCH is CAS'd on the row's updated_at,
    so a scheduled run finalizing mid-teardown loses the swap (409); it is
    retried a few times. A leak that outlives the retries is not merely logged —
    ``script_sweeper`` re-checks after deletion and fails the teardown, since a
    logged warning is discarded on a passing test (no ``log_cli``).
    """
    response = await _send_retrying_cas(
        lambda: client.patch(
            f"{entmoot_url}/scripts/{script_id}/schedule",
            json={"cron_schedule": None, "schedule_timezone": "UTC"},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=15.0,
        ),
        f"disable-schedule {script_id}",
    )
    if response is not None and response.status_code not in (200, 404):
        _log.warning(
            "Disable-schedule for %s returned %s; an every-minute cron may leak "
            "if the row is not also deleted",
            script_id,
            response.status_code,
        )


async def verify_scripts_gone(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_ids: list[str],
) -> list[str]:
    """Return the ids that still exist with an ENABLED schedule after teardown.

    A 404 (deleted) or a disabled row is clean; only a surviving row still
    submitting on its cron is a leak. A probe that itself errors is not a proven
    leak, so it is logged and skipped rather than failing the teardown.
    """
    leaked: list[str] = []
    for script_id in script_ids:
        try:
            resp = await client.get(
                f"{entmoot_url}/scripts/{script_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            )
        except Exception as e:  # noqa: BLE001 - a probe failure is not a proven leak
            _log.warning("Leak-check GET %s failed: %s", script_id, e)
            continue
        if resp.status_code == 200 and resp.json().get("schedule_enabled"):
            leaked.append(script_id)
    return leaked


async def save_script_rest(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    name: str,
    code: str,
    description: str = "",
    params: dict | None = None,
    script_id: str | None = None,
) -> dict:
    """Persist a script via entmoot REST and return the stored row.

    The replacement for opening an MCP session against roots-aspen and calling
    SaveScript: scripts live in entmoot now and that server is gone. It also
    removes the MCP plumbing and the JSON-out-of-tool-text extraction from tests
    that were never about either — a failed save is now an HTTP status.
    """
    body: dict = {
        "id": script_id or f"script-{uuid4().hex}",
        "name": name,
        "code": code,
        "description": description or name,
        "params": params or {},
        "sdk_scopes": list(DEFAULT_SDK_SCOPES),
        # The SDK path stamps provenance (source execution + the SDK surface the
        # code was authored against); the REST path takes it from the caller. A
        # test seeding a script must supply it, or it asserts a row shape the real
        # authoring path never produces.
        "provenance": {"source_execution_id": None, "sdk_version": SANDBOX_SDK_VERSION},
    }
    response = await client.post(
        f"{entmoot_url}/scripts",
        json=body,
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
    )
    assert response.status_code == 201, (
        f"script save failed: {response.status_code} {response.text}"
    )
    return response.json()


async def execute_script_rest(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    script_id: str,
    *,
    parameter_overrides: dict | None = None,
) -> str:
    """Queue a saved script run and return its execution id.

    Fire-and-forget, matching the SDK verb: the run goes onto the Valkey job
    stream for the worker fleet, so callers poll the execution rather than
    blocking on the submission.
    """
    params: dict = {"type": "script", "script_id": script_id}
    if parameter_overrides:
        params["parameter_overrides"] = parameter_overrides
    response = await client.post(
        f"{entmoot_url}/executions",
        json={"params": params, "workspace_id": workspace_id},
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
    )
    assert response.status_code in (200, 201, 202), (
        f"script execute failed: {response.status_code} {response.text}"
    )
    return response.json()["execution_id"]


async def set_schedule_rest(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    script_id: str,
    cron: str | None,
    *,
    timezone: str = "UTC",
) -> httpx.Response:
    """Attach or clear a script's cron. A null cron unschedules the script.

    There is no grant to revoke: a scheduled run derives its authority from the
    owner's live workspace membership at run time, so clearing the cron is all
    that stops it. Returns the raw response so tests can assert rejection
    statuses (an invalid cron used to surface as an MCP tool error).
    """
    return await client.patch(
        f"{entmoot_url}/scripts/{script_id}/schedule",
        json={"cron_schedule": cron, "schedule_timezone": timezone},
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
    )


TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "timed_out"})
"""Execution states a run never leaves. Mirrors ExecutionStatus.is_terminal."""


async def poll_execution_rest(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    execution_id: str,
    *,
    attempts: int = 30,
    delay_s: float = 2.0,
) -> dict:
    """Poll a run's status until terminal, or return the last state seen.

    Replaces polling aspen's GetExecutionStatus over MCP — which was itself an
    HTTP hop to entmoot's own execution API from another service. This reads that
    API directly.

    Returns the last observed state rather than raising on timeout: callers assert
    on the status they expected, and "still running after N attempts" is a more
    useful failure message than a bare TimeoutError.
    """
    state: dict = {}
    headers = {
        "X-Fangorn-Workspace": workspace_id,
        "Authorization": f"Bearer {auth_token}",
    }
    for _ in range(attempts):
        response = await client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers=headers,
            timeout=20.0,
        )
        if response.status_code == 200:
            state = response.json()
            if state.get("status") in TERMINAL_STATUSES:
                return state
        await asyncio.sleep(delay_s)
    return state


async def run_script_rest(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    script_id: str,
    *,
    parameter_overrides: dict | None = None,
    attempts: int = 30,
    delay_s: float = 2.0,
) -> dict:
    """Queue a script run and block until it reaches a terminal state.

    The replacement for ``ExecuteScript(wait_for_completion=True)``. That flag is
    gone by design: the tool used to block inside the agent's turn while polling
    over HTTP, so submission and waiting are now separate — enqueue, then poll.
    Tests that want the old blocking shape use this; tests asserting the
    fire-and-forget contract use ``execute_script_rest`` alone.

    Returns the terminal status dict, with ``execution_id`` guaranteed present.
    """
    execution_id = await execute_script_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        script_id,
        parameter_overrides=parameter_overrides,
    )
    state = await poll_execution_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        execution_id,
        attempts=attempts,
        delay_s=delay_s,
    )
    state.setdefault("execution_id", execution_id)
    return state

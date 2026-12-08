"""Capability tests for script scheduling and scheduled execution.

Cross-service tests: script scheduling + Xylem (scripts table) + Warden
(derived authority) + Entmoot (script execution).

A scheduled run's authority is DERIVED, not stored: the schedule records only
its declared owner (``principal_id``) and workspace, and at run time Warden
mints a token acting as that owner from their live workspace membership (via
``POST /api/v1/executions/scheduled``). There is no per-schedule delegation
grant to mint, rotate, revoke, or reap, so unscheduling/deleting revokes
nothing.

Tests the full scheduling lifecycle:
- ScheduleScript records the owner-derived schedule_context and sets fields
- Invalid cron expressions are rejected
- Rescheduling updates the cron; there is no old grant to revoke
- Scheduled scripts can be executed via the unified execution API
- Workspace isolation holds for scheduled resources

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/aspen/test_scheduling.py -v
"""

import asyncio
import time
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from fixtures import scripts
from fixtures.scripts import (
    delete_datasets,
    delete_scripts,
    disable_script_schedule,
    output_dataset_ids,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
]

# Agent-authored code the scheduler tests persist as a runnable script via
# SaveScript (the no-LLM replacement for the old LLM-authoring path). A single
# fetch of a proven-good source: it runs clean, emits tool activity
# (ToolCall/ToolReturn), and persists an output dataset — everything the
# scheduler assertions below require (completes, does real tool work, produces
# output) without depending on LLM generation quality or on guessing a SQL table
# name. The trailing bare expression is the script's output.
_SEED_SCRIPT = 'fires = data.sources.usa_wildfires(where="1=1")\nfires'

# A script that references a server that no longer exists — the exact pathology
# from the 2026-07-27 review-env sweep (a plan pointing at long-removed
# roots-maritime). Every fire hits the gateway, gets a "does not resolve" error
# (404 / not found), and can NEVER succeed on retry: the permanent-failure signal
# that auto-suspend must trip on after a single fire. `tools.call` is the generic
# bridge to any authorized MCP tool by qualified name; `tools` is in
# DEFAULT_SDK_SCOPES, so the sandbox exposes it.
_DEAD_TOOL_SCRIPT = 'tools.call("roots-maritime_GetAISPositions")'


async def _save_seed_script(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    name: str,
) -> str:
    """Persist the seed script and return its script id.

    Delegates to the shared ``save_script_rest`` helper rather than POSTing here:
    a hand-rolled body omitted ``sdk_scopes``, so the row stored ``[]`` and every
    scheduled run of it died with ``NameError: name 'data' is not defined`` — the
    sandbox builds namespaces from that column, so an empty list means the script
    gets NO SDK at all. It also omitted ``provenance``. One helper, one shape.

    This used to open an MCP session against roots-aspen and call SaveScript;
    scripts live in entmoot now and that server is gone.
    """
    row = await scripts.save_script_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        name=name,
        code=_SEED_SCRIPT,
        description="Fetch active US wildfires (scheduler test seed)",
    )
    assert row["id"].startswith("script-"), f"no script id returned: {row}"
    return row["id"]


@pytest.fixture
async def created_script(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
) -> AsyncIterator[dict]:
    """Persist a runnable script via Aspen SaveScript, delete on teardown.

    SaveScript stores agent-authored code (``_SEED_SCRIPT`` — a single proven-good
    source fetch) as a flat script row. That makes this fixture deterministic by
    construction — the scheduler tests that depend on it assert scheduler behavior
    against a known-runnable script, with no generation step to re-roll (the
    cold-start authoring path measured ~38% L2, which is why intent-only made
    these tests flaky).
    """
    script_id = await _save_seed_script(
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        "wildfire-scheduler-seed",
    )

    yield {
        "script_id": script_id,
        "workspace_id": workspace_id,
    }

    # Teardown: turn the schedule OFF BEFORE deleting the script. A test may
    # have scheduled this script after the fixture yielded, so an un-disabled
    # `* * * * *` cron would keep firing every minute against a now-missing
    # script and flake this whole suite on shared clusters. Derived authority
    # means there is no grant to revoke — clearing the cron is what stops it.
    await disable_script_schedule(
        authenticated_client, entmoot_url, workspace_id, script_id
    )
    # Sweep the output datasets this script's runs persisted. The scheduler tests
    # fire an every-minute cron (3+ runs each), and every completed run writes
    # output datasets into the shared workspace. Without this they accumulate as
    # the highest-volume leak in the suite (same class the
    # deterministic/alert/grounded/authoring tests already close). Collect the
    # produced ids from each of this script's executions, delete those datasets,
    # then delete the script itself (a flat row, removed via the scripts endpoint
    # — not /datasets).
    output_ids = await _script_output_dataset_ids(
        authenticated_client, entmoot_url, workspace_id, script_id
    )
    await delete_datasets(authenticated_client, xylem_url, workspace_id, output_ids)
    await delete_scripts(authenticated_client, entmoot_url, workspace_id, [script_id])
    # Fail the teardown (not just log) if the script survived with a live
    # schedule: these tests schedule `* * * * *` crons, so a lost unschedule/
    # delete CAS here is the every-minute worker-pool starvation the disable
    # above exists to prevent. A logged warning is invisible on a passing test.
    leaked = await scripts.verify_scripts_gone(
        authenticated_client, entmoot_url, workspace_id, [script_id]
    )
    if leaked:
        pytest.fail(
            f"created_script teardown leaked {script_id} with a live schedule: "
            "the unschedule/delete CAS was lost past its retries — an every-minute "
            "cron now fires unattended in the shared workspace."
        )


@pytest.fixture
async def scheduled_script(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    created_script: dict,
) -> dict:
    """Schedule an existing script (requires the script already persisted)."""
    script_id = created_script["script_id"]
    response = await scripts.set_schedule_rest(
        authenticated_client,
        entmoot_url,
        workspace_id,
        auth_token,
        script_id,
        "30 8 * * MON-FRI",
    )
    assert response.status_code == 200, f"schedule failed: {response.text}"
    return {"script_id": script_id, "workspace_id": workspace_id}


@pytest.fixture
async def ws1_owned_script(
    ws1_client: httpx.AsyncClient,
    xylem_url: str,
    entmoot_url: str,
    ws1_workspace_id: str,
    ws1_auth_token: str,
) -> AsyncIterator[str]:
    """A real script owned by workspace 1, torn down by workspace 1.

    The bind target for the genuine cross-workspace isolation tests: ws1 persists
    a real ``script-<uuid>`` row (via SaveScript with ws1's own credentials), then
    ws2 attempts to reach it. Because the id truly exists in ws1, a ws2 access
    that is refused proves ISOLATION — not merely that a fabricated id is missing.
    Teardown runs as ws1 (turn the schedule off first, then delete the row) so
    the isolation boundary is cleaned up by its owner.
    """
    script_id = await _save_seed_script(
        ws1_client,
        entmoot_url,
        ws1_workspace_id,
        ws1_auth_token,
        "ws1-isolation-seed",
    )
    yield script_id
    await disable_script_schedule(ws1_client, entmoot_url, ws1_workspace_id, script_id)
    await delete_scripts(ws1_client, entmoot_url, ws1_workspace_id, [script_id])


# reruns=1, not 2: every test in here WAITS on a real scheduler tick
# (~3.5min worst case), so a second retry costs ~10min of a shared
# 45-minute job budget and has never converted a red run to green —
# a dead scheduler fails identically all three times.
@pytest.mark.flaky(reruns=1, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestSchedulerActuallyFires:
    """The scheduler daemon must AUTO-EXECUTE a scheduled script.

    Every other scheduling test stops at "the schedule fields were written" —
    none verify the entmoot scheduler CronJob actually picks the script up and
    submits an execution. That is a false-confidence gap: the scheduler could be
    dead and all those tests stay green while no scheduled script ever runs.

    This test schedules a script for every-minute cron, snapshots the
    workspace's execution IDs, then waits for the scheduler (a K8s CronJob
    that ticks every 60s, minute-granularity) to submit an execution the
    test never asked for. A NEW execution appearing proves the scheduler
    fired end-to-end (schedule -> scheduler tick -> Warden mints a token from
    the owner's live membership -> Entmoot execution).
    """

    @pytest.mark.timeout(360)
    async def test_scheduled_script_auto_executes(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        created_script: dict,
    ) -> None:
        script_id = created_script["script_id"]

        # Snapshot executions that exist BEFORE scheduling.
        before = {
            e["id"]
            for e in await _list_executions(
                authenticated_client, entmoot_url, workspace_id, script_id=script_id
            )
        }

        # Schedule the script to run every minute.
        schedule_result = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            "* * * * *",
        )
        assert schedule_result.status_code == 200, schedule_result.text

        # Poll for a new execution the scheduler submitted FOR THIS SCRIPT.
        # Matching by script_id (not just "any new id") is essential on
        # shared/review clusters where many scheduled scripts fire every tick —
        # grabbing the first new id would assert against the wrong run.
        new_execution_id = await _await_scheduled_execution(
            authenticated_client, entmoot_url, workspace_id, script_id, before
        )
        assert new_execution_id is not None, (
            "Scheduler did not auto-execute THIS script within ~3.5 min. The "
            "scheduler CronJob may be dead or not evaluating due schedules — a "
            "class of failure the schedule-creation tests cannot detect."
        )

        # A new id appearing only proves the scheduler *enqueued* something. The
        # scheduler-submitted job runs under DERIVED authority: the worker calls
        # Warden's /executions/scheduled to mint a real execution token acting as
        # the schedule's declared owner, from that owner's live workspace
        # membership, then fetches the script and runs it. If that mint fails
        # (the owner lost membership, the workspace was archived, or the worker
        # calls Warden unauthenticated), the execution still gets an id but
        # terminates 'failed' — and a test that stops at "an id appeared" stays
        # green through exactly that bug. So drive it to terminal and require
        # success.
        terminal = {"completed", "failed", "cancelled"}
        status: str = "queued"
        status_body: dict = {}
        for _ in range(60):  # 60 * 2s = 120s
            status_response = await authenticated_client.get(
                f"{entmoot_url}/executions/{new_execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            )
            assert status_response.status_code == 200, (
                f"Status fetch failed: {status_response.status_code} "
                f"{status_response.text}"
            )
            status_body = status_response.json()
            status = status_body["status"]
            if status in terminal:
                break
            await asyncio.sleep(2)
        else:
            pytest.fail(
                f"Scheduled execution {new_execution_id} did not reach a "
                f"terminal state within 120s. Last status: {status}"
            )

        # The whole point of the scheduler is to run scripts on the owner's
        # behalf via derived authority. 'failed' here means the mint-from-live-
        # membership path is broken, not that scheduling fired — assert it
        # actually ran to completion.
        assert status == "completed", (
            f"Scheduler-submitted execution {new_execution_id} did not complete "
            f"(derived-authority mint / script run failed): status={status}, "
            f"error={status_body.get('error')}, body={status_body}"
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestScheduleValidation:
    """Test ScheduleScript input validation."""

    async def test_invalid_cron_expression_rejected(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """ScheduleScript rejects semantically invalid cron expressions."""
        script_id = await _save_seed_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            "cron-validation-seed",
        )
        script_sweeper.append(script_id)
        response = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            "99 99 99 99 99",
        )
        assert response.status_code == 422, (
            "Expected invalid cron to be rejected"
            f" — got {response.status_code}: {response.text}"
        )

    async def test_malformed_cron_expression_rejected(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """ScheduleScript rejects structurally malformed cron (wrong field count)."""
        script_id = await _save_seed_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            "cron-malformed-seed",
        )
        script_sweeper.append(script_id)
        response = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            "not a cron",
        )
        assert response.status_code == 422, (
            "Expected malformed cron to be rejected"
            f" — got {response.status_code}: {response.text}"
        )

    async def test_schedule_missing_script_rejected(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """ScheduleScript rejects a script id that does not exist at all.

        Honest missing-id coverage (distinct from the cross-workspace isolation
        tests below, which schedule a REAL id that lives in another workspace).
        The id never existed, so xylem's PATCH 404s and the tool returns an error.
        """
        response = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            "script-does-not-exist-anywhere",
            "0 8 * * *",
        )
        assert response.status_code == 404, (
            "Expected scheduling a nonexistent script to fail"
            f" — got {response.status_code}: {response.text}"
        )


# reruns=1 for the same reason as TestSchedulerActuallyFires: the
# stops-being-submitted test blocks on a real scheduler tick plus a >60s no-fire
# poll, so a second retry costs ~2.5min of a shared job budget. Its one real
# flake was the mid-tick snapshot race fixed below, not nondeterminism a retry
# could paper over.
@pytest.mark.flaky(reruns=1, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestUnschedule:
    """A schedule must be turn-off-able WITHOUT deleting the script.

    Regression guard for a live-drive finding: ScheduleScript hardcoded
    schedule_enabled=True and no verb set it back, so a script asked to stop
    kept firing every minute and deleting it was the only escape.
    """

    async def test_unschedule_disables_the_schedule_and_keeps_the_script(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        headers = {"X-Fangorn-Workspace": workspace_id}
        script_id = f"script-{uuid4().hex}"
        script_sweeper.append(script_id)
        created = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            headers=headers,
            json={"id": script_id, "name": "unschedule-me", "code": "x = 1\nx"},
        )
        assert created.status_code in (200, 201), created.text

        scheduled = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            "* * * * *",
        )
        assert scheduled.status_code == 200, scheduled.text
        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()
        assert row["schedule_enabled"] is True, row
        assert row["next_run_at"], row

        # A null cron IS the unschedule: it clears the cron and disables the
        # schedule (derived authority means there is no grant to revoke).
        off = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            None,
        )
        assert off.status_code == 200, off.text

        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()
        # Schedule is genuinely off — not merely flagged disabled with a live cron.
        assert row["schedule_enabled"] is False, row
        assert row["cron_schedule"] is None, row
        assert row["next_run_at"] is None, row
        # ...and the script itself survives (unschedule != delete).
        assert row["id"] == script_id
        assert row["code"] == "x = 1\nx"

    # Needs longer than the 120s global default (pyproject.toml addopts): this
    # waits out the script-scheduler CronJob's one-minute cadence more than
    # once, to see a tick happen and then a later tick NOT happen. Measured at
    # ~154s. Without this marker the test can only pass by finishing early or on
    # a rerun — flaky by construction, not by environment, which is why its
    # slower siblings below already carry markers.
    @pytest.mark.timeout(420)
    async def test_unscheduled_script_stops_being_submitted(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """The behaviour the flags only imply: the scheduler STOPS submitting.

        The sibling test asserts the schedule row is cleared. That is necessary
        but not sufficient — the user-visible bug was a script that KEPT RUNNING
        every minute after being asked to stop. Only an end-to-end check against
        the real scheduler loop can prove it stopped, which is why this lives in
        integration rather than a unit test.

        Shape: schedule every minute, wait for a real scheduler-submitted run to
        confirm the loop is alive and picking this script up, unschedule, then
        assert no FURTHER run is submitted across more than one tick.
        """
        headers = {"X-Fangorn-Workspace": workspace_id}
        script_id = await _save_seed_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            "unschedule-stops-firing",
        )
        script_sweeper.append(script_id)

        before = {
            e["id"]
            for e in await _list_executions(
                authenticated_client, entmoot_url, workspace_id, script_id=script_id
            )
        }
        await _schedule_every_minute(
            authenticated_client, entmoot_url, workspace_id, auth_token, script_id
        )

        # Confirm the scheduler is actually firing THIS script. Without this the
        # test could "pass" on a dead scheduler and prove nothing.
        fired = await _await_scheduled_execution(
            authenticated_client, entmoot_url, workspace_id, script_id, before
        )
        assert fired, (
            "scheduler never submitted a run while scheduled — cannot prove "
            "unscheduling stopped anything"
        )

        off = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            None,
        )
        assert off.status_code == 200, off.text

        # Let any submission already IN FLIGHT from the current tick land before
        # snapshotting. The scheduler reads the due list, mints a token from the
        # owner's live membership and writes the execution record over several
        # hops, so an UnscheduleScript that lands mid-tick still produces one
        # legitimate run — which used to
        # appear AFTER this snapshot and get misreported as "fired after being
        # unscheduled" (the source of this test's reruns). This does not weaken
        # the assertion: a schedule that truly did not stop fires every minute,
        # so the >60s poll below still catches the next one.
        await asyncio.sleep(15)

        # Everything submitted up to the moment we turned it off.
        at_off = {
            e["id"]
            for e in await _list_executions(
                authenticated_client, entmoot_url, workspace_id, script_id=script_id
            )
        }
        # Cross ONE minute boundary, polling so a violation is caught the moment
        # it happens instead of after a fixed wait. A still-live `* * * * *` cron
        # fires every tick, so one boundary is enough to prove it stopped —
        # spanning two only doubled the wall clock (this suite shares a 45-minute
        # job budget with @flaky reruns, so a blind sleep here is paid 3x).
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            await asyncio.sleep(5)
            after = {
                e["id"]
                for e in await _list_executions(
                    authenticated_client, entmoot_url, workspace_id, script_id=script_id
                )
            }
            assert after == at_off, (
                f"scheduler submitted {sorted(after - at_off)} for {script_id} "
                "AFTER it was unscheduled — the schedule did not actually stop"
            )
        # The script is still there to be re-scheduled or run on demand.
        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()
        assert row["id"] == script_id
        assert row["schedule_enabled"] is False

        # Sweep the datasets this script's runs persisted. The test deliberately
        # waits for a real scheduled run to land before unscheduling, and the
        # every-minute cron keeps firing until it does, so one or more wildfires
        # output datasets are now in the shared workspace — the suite's
        # highest-volume leak class. script_sweeper only tears down the script
        # ROW; feed it the output ids too (it deletes any non-``script-`` id as a
        # dataset). Collected AFTER unscheduling so no further run can slip in
        # behind the sweep, and via _script_output_dataset_ids so EVERY run of
        # this script is covered rather than just the one we waited on.
        script_sweeper.extend(
            await _script_output_dataset_ids(
                authenticated_client, entmoot_url, workspace_id, script_id
            )
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestScheduleContext:
    """ScheduleScript records an owner-derived schedule_context.

    Authority for a scheduled run is DERIVED from the owner's live workspace
    membership at run time, not from a persisted delegation grant, so the stored
    ``schedule_context`` names the owner (``principal_id``) and the scheduler
    delegate. There is no grant to mint on schedule or to revoke on reschedule.
    """

    async def test_schedule_records_owner_derived_context(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        scheduled_script: dict,
    ) -> None:
        """A scheduled script's schedule_context names the owner + scheduler
        delegate and requests read+execute scopes."""
        script_id = scheduled_script["script_id"]

        response = await authenticated_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200

        meta = response.json()
        assert meta["schedule_enabled"] is True
        assert meta["cron_schedule"] == "30 8 * * MON-FRI"

        schedule_ctx = meta.get("schedule_context")
        assert schedule_ctx is not None, "schedule_context missing from script"
        assert schedule_ctx["delegate_id"] == "entmoot-scheduler"
        # The owner the run will act as, and exactly the scopes it needs.
        assert schedule_ctx.get("principal_id"), schedule_ctx
        assert set(schedule_ctx.get("scopes") or []) == {"read", "execute"}

    async def test_reschedule_updates_cron_and_keeps_derived_context(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
        scheduled_script: dict,
    ) -> None:
        """Rescheduling updates the cron and rewrites the derived context.

        There is no old grant to revoke: the context stays owner-derived across
        the change.
        """
        script_id = scheduled_script["script_id"]

        # Reschedule with a new cron + timezone.
        result = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            "0 12 * * *",
            timezone="Europe/London",
        )
        assert result.status_code == 200, f"Reschedule failed: {result.text}"

        # The new schedule is in effect and its context is still owner-derived.
        meta = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
        ).json()
        assert meta["cron_schedule"] == "0 12 * * *"
        new_ctx = meta["schedule_context"]
        assert new_ctx["delegate_id"] == "entmoot-scheduler"
        assert set(new_ctx.get("scopes") or []) == {"read", "execute"}


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestScriptExecutionSubmission:
    """Test script execution via the unified execution API (REST /executions)."""

    async def test_submit_script_execution_returns_202(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        created_script: dict,
    ) -> None:
        """POST /executions with script type returns 202."""
        script_id = created_script["script_id"]

        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "script",
                    "script_id": script_id,
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 202, (
            f"Expected 202, got {response.status_code}: {response.text}"
        )
        data = response.json()
        assert "execution_id" in data
        assert data["status"] == "queued"

    async def test_script_execution_completes(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        created_script: dict,
    ) -> None:
        """Script execution runs to COMPLETION (not just any terminal state).

        The services this script needs are require_*-gated, so a 'failed'
        terminal state is a real regression, not an expected outcome. The
        previous version accepted `status in {completed, failed, cancelled}`,
        which passed even when the script crashed — a false-confidence dud.
        """
        script_id = created_script["script_id"]

        submit_response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "script",
                    "script_id": script_id,
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit_response.status_code == 202
        execution_id = submit_response.json()["execution_id"]

        # Poll until terminal or timeout
        terminal_statuses = {"completed", "failed", "cancelled"}
        status_body: dict = {}
        for _ in range(60):
            status_response = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert status_response.status_code == 200
            status_body = status_response.json()
            status = status_body["status"]
            if status in terminal_statuses:
                break
            await asyncio.sleep(2)
        else:
            pytest.fail(
                f"Execution {execution_id} did not reach terminal state "
                f"within 120s. Last status: {status}"
            )

        # Must actually SUCCEED — failed/cancelled is a regression here.
        assert status == "completed", (
            f"Script execution did not complete successfully: status={status}, "
            f"error={status_body.get('error')}, body={status_body}"
        )

    async def test_script_execution_streams_events(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        created_script: dict,
    ) -> None:
        """Script execution emits SSE events including response_start/response_end."""
        script_id = created_script["script_id"]

        submit_response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "script",
                    "script_id": script_id,
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit_response.status_code == 202
        execution_id = submit_response.json()["execution_id"]

        # Wait for execution to complete, then fetch events as JSON
        # (avoids SSE timing race where execution finishes before stream connects)
        final_status = "queued"
        for _ in range(60):
            status_resp = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            final_status = status_resp.json()["status"]
            if final_status in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(2)

        # The script's services are all require_*-gated, so a non-completed run
        # is a real regression, not an expected outcome. Previously this test
        # tolerated 'failed' (accepting "no events because it crashed"), which
        # let a broken execution path pass. Require completion, then require the
        # events that a completed run must emit.
        assert final_status == "completed", (
            f"Script execution did not complete: status={final_status}, "
            f"body={status_resp.json()}"
        )

        events_resp = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/events?format=json",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert events_resp.status_code == 200, (
            f"Events fetch failed for completed execution: "
            f"{events_resp.status_code} {events_resp.text}"
        )
        events = events_resp.json()
        event_types = [e.get("type", "") for e in events]
        assert "response_start" in event_types, (
            f"Missing response_start. Got: {event_types}"
        )
        assert "response_end" in event_types, (
            f"Missing response_end. Got: {event_types}"
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestScriptWorkspaceIsolation:
    """Scripts are isolated to the workspace that owns them.

    Genuine cross-workspace tests: ws1 persists a REAL script, then ws2 (a
    different user, different workspace) must be unable to read, schedule,
    execute-to-success, or delete it. Because the id truly exists in ws1, a
    refusal proves isolation — unlike the old version, which used a fabricated
    "does-not-exist" id and therefore only proved that missing ids fail (the
    honest missing-id case now lives in
    ``TestScheduleValidation.test_schedule_missing_script_rejected``). Mirrors
    ``capabilities/data/test_workspace_isolation.py``.
    """

    @pytest.mark.failure_mode
    async def test_ws2_cannot_read_ws1_script(
        self,
        entmoot_url: str,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        xylem_url: str,
        ws1_owned_script: str,
    ) -> None:
        """A user cannot fetch a script that lives in another workspace."""
        script_id = ws1_owned_script

        # ws2 reaches into ws1's workspace — must be refused.
        get_response = await ws2_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert get_response.status_code in (403, 404), (
            f"ws2 read ws1's script (isolation breach): "
            f"{get_response.status_code} {get_response.text}"
        )

        # Sanity: the owner (ws1) can still read it — proves it genuinely exists,
        # so the refusal above was isolation, not a missing row.
        owner_get = await ws1_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert owner_get.status_code == 200, (
            f"ws1 could not read its own script: {owner_get.status_code} "
            f"{owner_get.text}"
        )

    @pytest.mark.failure_mode
    async def test_ws2_cannot_schedule_ws1_script(
        self,
        ws2_client: httpx.AsyncClient,
        entmoot_url: str,
        ws2_workspace_id: str,
        ws2_auth_token: str,
        ws1_owned_script: str,
    ) -> None:
        """A user cannot schedule a script that lives in another workspace."""
        script_id = ws1_owned_script

        # ws2 tries to schedule ws1's script from its own workspace. The script is
        # not in ws2's workspace, so the schedule must NOT succeed — succeeding
        # would attach a scheduler context to a foreign script.
        result = await scripts.set_schedule_rest(
            ws2_client,
            entmoot_url,
            ws2_workspace_id,
            ws2_auth_token,
            script_id,
            "0 8 * * *",
        )
        assert result.status_code in (403, 404), (
            "ws2 scheduled a script owned by ws1 (isolation breach): "
            f"{result.status_code} {result.text}"
        )

    @pytest.mark.failure_mode
    async def test_ws2_cannot_execute_ws1_script_to_success(
        self,
        ws2_client: httpx.AsyncClient,
        entmoot_url: str,
        ws2_workspace_id: str,
        ws1_owned_script: str,
    ) -> None:
        """Executing another workspace's script must fail, never complete.

        POST /executions always accepts (202) and runs async — the not-found-in-
        this-workspace failure surfaces at the worker. A 'completed' here would
        mean ws2 reached ws1's script (isolation breach); 'queued' means the
        worker never processed it. Only 'failed' is correct.
        """
        script_id = ws1_owned_script

        response = await ws2_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "script",
                    "script_id": script_id,
                },
            },
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )
        assert response.status_code == 202, (
            f"Expected 202 from execution submission, got "
            f"{response.status_code}: {response.text}"
        )
        execution_id = response.json()["execution_id"]

        # Poll until terminal — worker may take time to pick up.
        status = "queued"
        for _ in range(45):
            status_response = await ws2_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )
            status = status_response.json()["status"]
            if status in ("failed", "completed", "cancelled"):
                break
            await asyncio.sleep(2)

        assert status == "failed", (
            f"Cross-workspace script execution should end 'failed', got '{status}'. "
            f"A 'completed' here means isolation was breached; 'queued' means the "
            f"worker never processed the job."
        )

    @pytest.mark.failure_mode
    async def test_ws2_cannot_delete_ws1_script(
        self,
        entmoot_url: str,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        xylem_url: str,
        ws1_owned_script: str,
    ) -> None:
        """A user cannot delete a script that lives in another workspace."""
        script_id = ws1_owned_script

        # ws2 reaches into ws1's workspace to delete — must be refused.
        delete_response = await ws2_client.delete(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert delete_response.status_code in (403, 404), (
            f"ws2 deleted ws1's script (isolation breach): "
            f"{delete_response.status_code} {delete_response.text}"
        )

        # The script must still exist for its owner — the delete was refused, not
        # silently applied.
        verify = await ws1_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert verify.status_code == 200, (
            f"ws1's script vanished after a ws2 delete attempt: "
            f"{verify.status_code} {verify.text}"
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestExecuteScriptTool:
    """Test the ExecuteScript MCP tool (immediate execution via Aspen)."""

    async def test_execute_script_submits_to_entmoot(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """ExecuteScript tool submits the script and returns an execution_id."""
        # Persist a runnable script to execute (no-LLM SaveScript seed).
        script_id: str = await _save_seed_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            "execute-script-tool-seed",
        )
        script_sweeper.append(script_id)  # guaranteed teardown even if an assert fails
        # This test verifies the SUBMISSION + dispatch contract: the run gets a
        # real execution_id and the worker actually PICKS IT UP and RUNS it.
        # Whether the script ultimately succeeds depends on live-cluster data
        # availability and is covered by TestSchedulerActuallyFires — so the
        # assertions below are that the execution genuinely RAN (started +
        # terminal), not that it succeeded. Asserting only "queued" would accept
        # an execution that never left the stream.
        #
        # Submission is fire-and-forget now (the id goes on the Valkey stream for
        # the fleet), so run_script_rest enqueues and then polls to terminal —
        # what ExecuteScript's wait_for_completion=True used to do inside the tool.
        result_data = await scripts.run_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
        )
        assert result_data.get("execution_id"), (
            f"script run returned no execution_id: {result_data}"
        )

        # Verify the execution genuinely exists in entmoot as a script execution
        # that the worker actually ran (started_at set, terminal status reached).
        execution_id = result_data["execution_id"]
        status_response = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert status_response.status_code == 200, (
            f"Submitted execution {execution_id} not found in entmoot: "
            f"{status_response.status_code} {status_response.text}"
        )
        status_body = status_response.json()
        assert status_body["execution_type"] == "script"
        # The worker dispatched and ran it — proves the submit→execute pipe works,
        # not merely that a row was created in 'queued'.
        assert status_body.get("started_at"), (
            f"Script execution {execution_id} was never started by a worker: "
            f"{status_body}"
        )
        assert status_body["status"] in ("completed", "failed"), (
            f"Script execution {execution_id} did not reach a terminal state "
            f"(stuck in '{status_body['status']}'): {status_body}"
        )

        # Sweep the datasets this run persisted (the script row itself is torn
        # down by ``script_sweeper``). A completed run writes output datasets into
        # the shared workspace; delete them here so they don't accumulate.
        try:
            events_resp = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/events",
                params={"format": "json"},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            )
            if events_resp.status_code == 200:
                await delete_datasets(
                    authenticated_client,
                    xylem_url,
                    workspace_id,
                    output_dataset_ids(events_resp.json()),
                )
        except Exception:
            pass


async def _schedule_every_minute(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    script_id: str,
) -> None:
    """Put a script on an every-minute cron (entmoot REST)."""
    response = await scripts.set_schedule_rest(
        client, entmoot_url, workspace_id, auth_token, script_id, "* * * * *"
    )
    assert response.status_code == 200, f"schedule failed: {response.text}"


async def _scheduler_submissions(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_id: str,
) -> list[dict]:
    """The scheduler's submissions of THIS script, one row per cron window.

    Reads ``execution_records`` filtered to this script and keeps the rows whose
    id is scheduler-minted (``sched-<sha256(workspace:script:window)[:32]>``). That
    id is derived from the window, so it IS the 1:1 per-window submission marker:
    two submissions in one window would collide on it, which is precisely what the
    Valkey idempotency ledger prevents.

    This replaced a Warden-audit query. Every scheduled run used to fetch its
    script through ``GET /scripts/{id}``, so one ``read`` audit event under
    ``delegate_id="entmoot-scheduler"`` meant exactly one submission. The worker
    reads its own store now, so no audit event is emitted and the old signal is
    always empty — the tests failed with "scheduler never fired" while the
    scheduler was firing every minute. The execution row is the durable signal and
    does not depend on a cross-service HTTP call existing.
    """
    rows = await _list_executions(
        client, entmoot_url, workspace_id, script_id=script_id
    )
    return [r for r in rows if str(r.get("id", "")).startswith("sched-")]


async def _list_executions(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_id: str | None = None,
) -> list[dict]:
    """Return execution records (full dicts, not just ids).

    Pass ``script_id`` to scope the query SERVER-side. A bare ``limit=100`` over a
    shared workspace is not enough: many scheduled scripts on a busy shared/review
    cluster fire on every scheduler tick, so this window overflows and the run we
    are waiting for falls off page 1 — the assertion then fails as "scheduler did
    not auto-execute THIS script" when it actually did. Filtering by script_id
    removes the dependency on concurrent volume entirely.
    """
    params: dict[str, object] = {"limit": 100}
    if script_id:
        params["script_id"] = script_id
    resp = await client.get(
        f"{entmoot_url}/executions",
        params=params,
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=15.0,
    )
    assert resp.status_code == 200, f"List executions failed: {resp.text}"
    body = resp.json()
    items = body.get("items", body if isinstance(body, list) else [])
    return [e for e in items if isinstance(e, dict) and e.get("id")]


async def _execution_script_id(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, execution_id: str
) -> str | None:
    """The script id a given execution ran, from its status body.

    The `/executions` list record does not carry the script id, but the status
    endpoint does (`script_id` — the script this execution ran, equal to the
    script's xylem row id). Used to match a scheduler-submitted execution to
    *our* script.
    """
    resp = await client.get(
        f"{entmoot_url}/executions/{execution_id}/status",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=15.0,
    )
    if resp.status_code != 200:
        return None
    return resp.json().get("script_id")


async def _script_output_dataset_ids(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, script_id: str
) -> list[str]:
    """Output dataset ids produced by every execution of ``script_id``.

    Finds the workspace's executions that ran this script (matched by
    ``script_id``), reads each one's events, and collects the datasets those runs
    persisted — so a fixture teardown can delete them and not leak outputs into
    the shared workspace. Best-effort: skips executions whose events can't be
    read.
    """
    # Scoped server-side: an unscoped page-1 window overflows on a busy shared
    # cluster, so this script's own runs fall off it and their output datasets
    # never get swept — the exact leak this helper exists to prevent. Because
    # /executions?script_id= already filters server-side, the rows are ours; the
    # old per-row _execution_script_id re-check just paid an extra serial round
    # trip per execution to re-derive what the query guaranteed.
    executions = await _list_executions(
        client, entmoot_url, workspace_id, script_id=script_id
    )

    async def _events_of(eid: str) -> list:
        try:
            resp = await client.get(
                f"{entmoot_url}/executions/{eid}/events",
                params={"format": "json"},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            )
            return resp.json() if resp.status_code == 200 else []
        except Exception:
            return []

    # Concurrent, not serial: an every-minute cron leaves 3+ executions per
    # script, and teardown runs for EVERY test in this suite. Fetching each
    # one's events in sequence made cleanup a per-test tax measured in tens of
    # seconds (a test with no waits of its own still cost ~2min end to end).
    ids: set[str] = set()
    for events in await asyncio.gather(*(_events_of(e["id"]) for e in executions)):
        ids.update(output_dataset_ids(events))
    return list(ids)


async def _await_scheduled_execution(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_id: str,
    before: set[str],
    *,
    attempts: int = 42,
    delay: float = 5.0,
) -> str | None:
    """Poll for a NEW execution the scheduler submitted **for our script**.

    Critical: the scheduler fires *every* due schedule on the cluster, so on a
    shared/review cluster with many scheduled scripts, foreign executions appear
    each tick. Matching only "an id we didn't see before" grabs whichever script
    fired first — often an unrelated one — and asserts against the wrong run.
    Match on `script_id == script_id` so we assert on the execution the scheduler
    ran for *this* script.
    """
    for _ in range(attempts):
        await asyncio.sleep(delay)
        for e in await _list_executions(
            client, entmoot_url, workspace_id, script_id=script_id
        ):
            eid = e["id"]
            if eid in before:
                continue
            if await _execution_script_id(client, entmoot_url, workspace_id, eid) == (
                script_id
            ):
                return eid
    return None


# reruns=1, not 2: every test in here WAITS on a real scheduler tick
# (~3.5min worst case), so a second retry costs ~10min of a shared
# 45-minute job budget and has never converted a red run to green —
# a dead scheduler fails identically all three times.
@pytest.mark.flaky(reruns=1, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestScheduledWorkloadGuarantees:
    """Operational guarantees that make the scheduler trustworthy as a workload
    owner — beyond "it fires once". These are the properties that break silently
    in production: duplicate fires within a window, runs that 'complete' without
    doing any work, and a permanently-failing script that re-fires forever
    instead of auto-suspending.
    """

    @pytest.mark.timeout(420)
    async def test_scheduler_is_idempotent_within_a_window(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        workspace_id: str,
        auth_token: str,
        created_script: dict,
    ) -> None:
        """The scheduler must NOT submit the same script twice for the same
        minute-window, even though its CronJob ticks every 60s and may fire
        more than once within a minute. The Valkey idempotency ledger
        ({script_id}:{window}) is the guard; this proves it holds end-to-end.

        Attribution comes from the scheduler-minted execution id
        (``sched-<sha256(workspace:script:window)[:32]>``), which is derived from
        the window and so is a 1:1 per-window submission marker for THIS script.
        Asserts no two distinct such rows for this script share one minute bucket.
        """
        script_id = created_script["script_id"]
        await _schedule_every_minute(
            authenticated_client, entmoot_url, workspace_id, auth_token, script_id
        )

        # Poll for >= 3 distinct minute-windows instead of sleeping a flat 3.5
        # minutes. A double-fire shows up the moment it happens, so this fails
        # fast on a real violation and exits as soon as there is enough evidence
        # — the flat sleep paid full price on every run, and paid it twice more
        # under @flaky.
        # TWO distinct windows, not three. The assertion is per-window ("no
        # window holds >1 fetch"), so it is already decidable on the first
        # window; the second exists only to prove the scheduler kept running
        # rather than firing once and dying. A third window re-tests a property
        # two already established, at the cost of another full minute. Cap at
        # 150s so a genuinely dead scheduler still fails with a clear message
        # instead of hanging to the test timeout.
        deadline = time.monotonic() + 150
        events: list[dict] = []
        while time.monotonic() < deadline:
            await asyncio.sleep(10)
            events = await _scheduler_submissions(
                authenticated_client, entmoot_url, workspace_id, script_id
            )
            # The execution id encodes the window, so distinct ids == distinct
            # windows — no timestamp bucketing needed.
            minutes = {e.get("id") for e in events}
            # A duplicate within one window is the failure this test exists for;
            # surface it immediately rather than after the full observation.
            if len(events) > len(minutes):
                break
            if len(minutes) >= 2:
                break
        assert events, (
            "No scheduler-authorized fetch of this script in ~4 min — cannot "
            "assess idempotency (is the scheduler running and firing the script?)"
        )

        # The scheduler may TICK more than once within a minute, but the ledger
        # must ensure it SUBMITS the script at most once per window. Bucket by
        # started_at minute: two DISTINCT execution rows in one minute means the
        # ledger let a second submission through.
        #
        # (Two rows can never share an id — it is derived from the window — so a
        # double-fire shows up as two ids inside one minute, not as a duplicate id.)
        by_minute: dict[str, list[str]] = {}
        for e in events:
            minute = str(e.get("started_at") or e.get("created_at") or "")[:16]
            by_minute.setdefault(minute, []).append(str(e.get("id")))

        dupes = {m: ids for m, ids in by_minute.items() if len(set(ids)) > 1}
        assert not dupes, (
            f"Scheduler submitted this script more than once within a minute "
            f"window (idempotency ledger failed): {dupes}"
        )

    @pytest.mark.timeout(420)
    async def test_scheduled_run_produces_real_output(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        created_script: dict,
    ) -> None:
        """A scheduled run must actually DO WORK, not merely reach 'completed'.

        Drives a scheduler-submitted execution to completion and asserts it
        emitted tool activity (response_start/response_end + at least one
        tool_return) and a non-empty output summary — guarding the
        'green-but-anemic' failure where a script terminates clean having
        produced nothing.
        """
        script_id = created_script["script_id"]
        before = {
            e["id"]
            for e in await _list_executions(
                authenticated_client, entmoot_url, workspace_id, script_id=script_id
            )
        }
        await _schedule_every_minute(
            authenticated_client, entmoot_url, workspace_id, auth_token, script_id
        )

        new_id = await _await_scheduled_execution(
            authenticated_client, entmoot_url, workspace_id, script_id, before
        )
        assert new_id, (
            "Scheduler did not submit an execution for THIS script within ~3.5 min"
        )

        # Drive to terminal + require completion.
        terminal = {"completed", "failed", "cancelled"}
        status, body = "queued", {}
        for _ in range(60):
            resp = await authenticated_client.get(
                f"{entmoot_url}/executions/{new_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            )
            body = resp.json()
            status = body["status"]
            if status in terminal:
                break
            await asyncio.sleep(2)
        assert status == "completed", (
            f"Scheduled run did not complete: status={status}, body={body}"
        )

        # It must have produced real work: fetch events and require tool activity.
        events_resp = await authenticated_client.get(
            f"{entmoot_url}/executions/{new_id}/events",
            params={"format": "json"},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )
        assert events_resp.status_code == 200, (
            f"Events fetch failed for completed run: {events_resp.text}"
        )
        event_types = [e.get("type", "") for e in events_resp.json()]
        assert "response_end" in event_types, (
            f"Completed scheduled run emitted no response_end. Got: {event_types}"
        )
        assert any("tool" in t for t in event_types), (
            f"Completed scheduled run did NO tool work (green-but-anemic). "
            f"Event types: {event_types}"
        )

    @pytest.mark.timeout(420)
    async def test_a_permanently_failing_scheduled_script_auto_suspends(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A scheduled plan pointing at a server/tool that no longer resolves must
        auto-suspend instead of re-firing forever.

        End-to-end coverage of the whole auto-suspend wiring the unit tests can
        only stub: a scheduled run actually FAILS with a permanent "does not
        resolve" error -> the worker records it against the script -> the schedule
        flips ``schedule_enabled`` false and stamps ``schedule_suspended_at`` /
        ``schedule_suspend_reason`` -> those fields surface back through the
        scripts API. A regression anywhere in that chain (the branch never
        reached, the columns not written, the API fields not populated) passes
        unit CI silently, so it belongs at the capability stage.

        A PERMANENT failure trips on the FIRST fire (no waiting out K), which is
        also what keeps this test within one scheduler tick rather than several.
        """
        # A script whose body calls a removed server. Registered with the sweeper
        # up front so a raise in the schedule window still turns off its
        # every-minute schedule and deletes the row on teardown (auto-suspend
        # disables the schedule on failure; the sweeper is the belt-and-braces
        # that clears it if the test raises before auto-suspend trips).
        row = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="auto-suspend-dead-tool-seed",
            code=_DEAD_TOOL_SCRIPT,
            description="References a removed server (auto-suspend test seed)",
        )
        script_id = row["id"]
        script_sweeper.append(script_id)

        await _schedule_every_minute(
            authenticated_client, entmoot_url, workspace_id, auth_token, script_id
        )

        # Poll the script row until the backstop trips. The suspend is written in
        # the same finalize as the failed run, so schedule_suspended_at appearing
        # is the end-state signal — no need to separately await the execution.
        headers = {"X-Fangorn-Workspace": workspace_id}
        deadline = time.monotonic() + 300
        meta: dict = {}
        while time.monotonic() < deadline:
            await asyncio.sleep(10)
            meta = (
                await authenticated_client.get(
                    f"{entmoot_url}/scripts/{script_id}", headers=headers, timeout=15.0
                )
            ).json()
            if meta.get("schedule_suspended_at"):
                break

        assert meta.get("schedule_suspended_at"), (
            "A scheduled script that fails on every fire (references a removed "
            f"server) was never auto-suspended within the window: {meta}"
        )
        # Suspension disables the schedule (the scheduler stops firing it)...
        assert meta.get("schedule_enabled") is False, (
            f"Auto-suspended script still shows schedule_enabled true: {meta}"
        )
        # ...and stamps a human-readable reason that identifies the permanent
        # nature, so the suspension is inspectable rather than a silent stop.
        reason = meta.get("schedule_suspend_reason") or ""
        assert "permanent" in reason.lower(), (
            f"Auto-suspend reason did not name the permanent failure: {reason!r}"
        )

        # It must actually have FIRED at least once — the suspension is caused by a
        # failed run, not by never running. Guards against a false green where the
        # fields happened to be set without a real scheduled execution.
        submissions = await _scheduler_submissions(
            authenticated_client, entmoot_url, workspace_id, script_id
        )
        assert submissions, (
            "Script was auto-suspended but the scheduler never submitted it — the "
            "suspension did not come from a real failed scheduled run."
        )

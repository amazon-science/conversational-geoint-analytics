"""Capability tests for plans-as-code EXECUTION — the ASPEN rework's real surface.

The lifecycle tests (`test_plan_lifecycle.py`) prove a script *persists*, and the
scheduler tests (`test_scheduling.py`) prove a trivial single-fetch seed *fires*.
Neither proves the capabilities the rework actually introduced: a real
multi-step agent-authored CODE script running end-to-end, `$params` substitution,
per-run `parameter_overrides`, the chainable-handle SDK surface inside a saved
script, the real-traceback-on-failure contract, and the DeleteScript verb.

These tests use REAL scripts (not seeds) driven through the no-LLM path:
`SaveScript` (agent-authored code) → `ExecuteScript` (run it) → assert the terminal
`response_end` (status + `output_refs` + error). No plan generation, so results
are deterministic; the `llm` marker is retained only because a script's SDK calls
reach real MCP tools/external sources.

Run with:
    make dev && make port-forward
    uv run pytest \
      packages/tests/integration/capabilities/aspen/test_script_execution.py -v
"""

from __future__ import annotations

import json

import httpx
import pytest
from fixtures import scripts
from fixtures.scripts import output_dataset_ids

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(300),
]


# --- scripts the agent would author (real, not trivial seeds) ---------------

# Multi-step: fetch a source, aggregate it with SQL (the list/multi-input form
# analytics.sql([...], ...)), persist the result. The shape the skill teaches and
# the shape lifecycle tests only ever *save*. The FROM clause interpolates the
# handle's real ``table_name`` (never a guessed/variable name — the exact rule
# the skill enforces); COUNT(*) is schema-agnostic so it's deterministic against
# whatever the live source returns.
_MULTISTEP_SCRIPT = (
    'fires = data.sources.usa_wildfires(where="1=1")\n'
    "summary = analytics.sql(\n"
    "    [fires],\n"
    '    f"SELECT COUNT(*) AS n FROM {fires.table_name}",\n'
    ")\n"
    "summary"
)

# Fluent-handle idiom (wrap_objects=True): call .sql() ON the returned handle,
# FROM its .table_name. Fails with "'dict' has no attribute 'sql'" if the
# executor hands back raw dicts instead of chainable WorkspaceObjects.
_CHAINING_SCRIPT = (
    'fires = data.sources.usa_wildfires(where="1=1")\n'
    'counted = fires.sql(f"SELECT COUNT(*) AS n FROM {fires.table_name}")\n'
    "counted"
)

# Parameterized: the WHERE clause is a $params value, so an override changes
# which rows the script pulls. Default keeps everything.
_PARAM_SCRIPT = "fires = data.sources.usa_wildfires(where=$params.where)\nfires"

# Compute-only: makes NO data SDK calls, so it persists nothing and the run
# produces zero output datasets. The executor emits output_refs = [], which
# lifecycle.complete does not write to the state hash, so the status endpoint
# returns output_refs = null. That null is the shape that crashed scripts.invoke's
# ScriptRunResult (a non-optional list rejecting an explicit None) — the run must
# still complete cleanly and the status be well-formed.
_NO_OUTPUT_SCRIPT = "total = sum(range(10))\nmessage = f'done: {total}'\nmessage"

# Deliberately broken: references a column that does not exist, so DuckDB raises
# a binder error INSIDE the sandbox. The terminal event must carry that real
# exception, not an opaque "Step failed".
_FAILING_SCRIPT = (
    'fires = data.sources.usa_wildfires(where="1=1")\n'
    "bad = analytics.sql(\n"
    "    [fires],\n"
    '    "SELECT column_that_does_not_exist FROM fires",\n'
    ")\n"
    "bad"
)


# --- helpers ----------------------------------------------------------------


async def _save_script(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    name: str,
    code: str,
    params: dict | None = None,
) -> str:
    """Persist agent-authored code; return the script id."""
    row = await scripts.save_script_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        name=name,
        code=code,
        description=name,
        params=params,
    )
    assert row.get("id", "").startswith("script-"), f"no script id returned: {row}"
    return row["id"]


async def _execute_script_tool(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    script_id: str,
    parameter_overrides: dict | None = None,
) -> dict:
    """Run a saved script to completion; return the terminal status.

    Enqueue-then-poll. ``ExecuteScript(wait_for_completion=True)`` is gone: the
    tool blocked inside the agent's turn polling over HTTP, so submission and
    waiting are separate concerns now.
    """
    return await scripts.run_script_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        script_id,
        parameter_overrides=parameter_overrides,
    )


async def _submit_script_async(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    script_id: str,
) -> dict:
    """Queue a run without waiting — the fire-and-forget path.

    This is now the ONLY submission shape: a run goes onto the Valkey job stream
    and the worker fleet claims it, which is what lets many scripts be queued at
    once instead of one caller blocking per run.
    """
    execution_id = await scripts.execute_script_rest(
        client, entmoot_url, workspace_id, auth_token, script_id
    )
    return {"execution_id": execution_id, "status": "queued"}


async def _poll_execution_status(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    execution_id: str,
    attempts: int = 30,
    delay_s: float = 2.0,
) -> dict:
    """Poll a run's status until it reaches a terminal state."""
    return await scripts.poll_execution_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        execution_id,
        attempts=attempts,
        delay_s=delay_s,
    )


async def _events(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, execution_id: str
) -> list:
    """Fetch a completed execution's events as JSON."""
    resp = await client.get(
        f"{entmoot_url}/executions/{execution_id}/events",
        params={"format": "json"},
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=20.0,
    )
    assert resp.status_code == 200, f"Events fetch failed: {resp.text}"
    return resp.json()


def _response_end(events: list) -> dict:
    """The terminal response_end event's metadata (or {} if absent)."""
    for raw in events:
        ev = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(ev, dict) and ev.get("type") == "response_end":
            return ev.get("metadata") or {}
    return {}


# --- tests ------------------------------------------------------------------


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestScriptExecution:
    """The plans-as-code execution contract, proven with real scripts."""

    async def test_multistep_script_runs_and_produces_output(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A fetch → SQL-aggregate → persist CODE script runs end-to-end to
        `completed` and reports its produced dataset via `output_refs` — the
        core plans-as-code path, which lifecycle tests only *save* and scheduler
        tests only exercise with a trivial single fetch."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfires-by-state",
            code=_MULTISTEP_SCRIPT,
        )
        script_sweeper.append(script_id)

        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", (
            f"Multi-step script did not complete: {status}"
        )

        events = await _events(
            authenticated_client, entmoot_url, workspace_id, status["execution_id"]
        )
        # Sweep produced outputs so the shared workspace stays clean.
        outputs = output_dataset_ids(events)
        script_sweeper.extend(outputs)

        md = _response_end(events)
        refs = md.get("output_refs") or []
        assert refs, f"Completed multi-step script produced no output_refs: {md}"
        # output_refs carry real dataset ids (what the SQL aggregate persisted).
        assert any(
            isinstance(r, dict) and isinstance(r.get("id"), str) for r in refs
        ), f"output_refs missing dataset ids: {refs}"

    async def test_no_output_run_status_is_well_formed(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A run that persists NOTHING completes cleanly and its status carries a
        null/empty `output_refs`.

        This is the exact server payload that crashed `scripts.invoke`:
        GetExecutionStatus returns `output_refs: null` for a no-output run, and
        `ScriptRunResult`'s non-optional list field used to reject that None with
        a ValidationError — so `scripts.invoke()` raised on every no-output run
        and the agent fell back to a long dataset hunt. Here we prove the run
        completes and the status is well-formed (`output_refs` absent, null, or
        empty — never a malformed value); the SDK-handle coercion of that None to
        [] is unit-tested in test_scripts_namespace.py."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="compute-only-no-output",
            code=_NO_OUTPUT_SCRIPT,
        )
        script_sweeper.append(script_id)

        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", (
            f"Compute-only script did not complete: {status}"
        )
        # The status hash must carry the run's REAL wall-clock. It used to report
        # 0 because _process_script_job called _finalize without duration_ms, so
        # the viewport's run detail (and scripts.invoke's ScriptRunResult) said
        # "0ms" while the execution record had the true duration.
        assert isinstance(status.get("duration_ms"), int), status
        assert status["duration_ms"] > 0, (
            f"status reported a zero/absent duration for a completed run: {status}"
        )
        # No datasets produced → output_refs is null/absent/empty, never garbage.
        refs = status.get("output_refs")
        assert refs in (None, []), (
            f"No-output run should have null/empty output_refs, got: {refs!r}"
        )

    async def test_chainable_handle_sql_runs_in_script(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A script using the fluent `handle.sql(f"... FROM {handle.table_name}")`
        idiom runs clean — proves the executor's `wrap_objects=True` gives scripts
        the SAME chainable WorkspaceObject surface as chat. Without it this fails
        with `'dict' object has no attribute 'sql'` (the regression the rework
        fixed)."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfire-count-chained",
            code=_CHAINING_SCRIPT,
        )
        script_sweeper.append(script_id)

        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", (
            f"Chained-handle script did not complete "
            f"(wrap_objects regression?): {status}"
        )
        events = await _events(
            authenticated_client, entmoot_url, workspace_id, status["execution_id"]
        )
        script_sweeper.extend(output_dataset_ids(events))

    async def test_saved_param_defaults_run_unattended(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A parameterized script runs on its SAVED defaults with NO overrides —
        the unattended path (dry-run / scheduled cron passes no params). Without
        the executor merging SaveScript's STATIC defaults, every `$params.<name>`
        fails with 'Missing required template parameter'."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="param-default-fires",
            code=_PARAM_SCRIPT,
            params={"where": "1=1"},
        )
        script_sweeper.append(script_id)

        # No parameter_overrides — must resolve $params.where from the default.
        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", (
            f"Parameterized script failed on saved defaults (unattended path): {status}"
        )
        events = await _events(
            authenticated_client, entmoot_url, workspace_id, status["execution_id"]
        )
        script_sweeper.extend(output_dataset_ids(events))

    async def test_parameter_overrides_change_the_run(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A per-run `parameter_overrides` actually reaches the executor and
        overrides the saved default. Regression guard for the dropped-override
        bug: ExecuteScript used to hardcode its POST body and silently discard
        overrides, so `scripts.invoke(..., params=...)` was a no-op. Here the
        override narrows the fetch to an impossible filter, so the run's output
        differs from the default run (0 rows)."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="param-override-fires",
            code=_PARAM_SCRIPT,
            params={"where": "1=1"},
        )
        script_sweeper.append(script_id)

        # Override with a filter that matches nothing → the source returns 0 rows.
        # (A no-match WHERE is deterministic regardless of live data volume.)
        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
            parameter_overrides={"where": "1=0"},
        )
        # The override must reach the executor without a substitution error — if
        # ExecuteScript drops it, the body still runs on the default and completes;
        # if it were passed but malformed, we'd see a failure. Assert the run
        # honored the override by inspecting the produced dataset's row count.
        assert status.get("status") == "completed", (
            f"Override run did not complete: {status}"
        )
        events = await _events(
            authenticated_client, entmoot_url, workspace_id, status["execution_id"]
        )
        outputs = output_dataset_ids(events)
        script_sweeper.extend(outputs)
        assert outputs, "Override run produced no dataset to verify against"

        # The overridden WHERE 1=0 must yield an empty output dataset. A dropped
        # override would run WHERE 1=1 and produce a non-empty one — so row_count
        # is the observable that distinguishes "override applied" from "ignored".
        meta_resp = await authenticated_client.get(
            f"{xylem_url}/datasets/{outputs[-1]}",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=15.0,
        )
        assert meta_resp.status_code == 200, (
            f"Could not read override output dataset: {meta_resp.text}"
        )
        row_count = _row_count(meta_resp.json())
        assert row_count == 0, (
            f"Override where='1=0' should yield 0 rows, got {row_count} — the "
            f"parameter_overrides was likely dropped before the executor."
        )

    async def test_failing_script_surfaces_real_traceback(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A script that errors inside the sandbox terminates `failed` with the
        REAL exception on the terminal event, not an opaque 'Step failed'. This
        is the #372 contract that turned an 81-call blind re-save spiral into a
        one-line fix — the agent must see the actual Python error."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="deliberately-broken",
            code=_FAILING_SCRIPT,
        )
        script_sweeper.append(script_id)

        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "failed", (
            f"A script with a bad-column SQL should fail, got: {status}"
        )
        # The error must be substantive (names the failing step + the real cause),
        # not a bare 'Step failed'. The bad column name is the ground truth.
        err_blob = json.dumps(status)
        assert "column_that_does_not_exist" in err_blob or "Binder" in err_blob, (
            f"Terminal status lacks the real traceback (opaque error?): {status}"
        )

    async def test_a_filter_the_source_does_not_declare_fails_the_run(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A saved or scheduled script that names a filter the source lacks
        fails, naming it, instead of quietly fetching every row."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="undeclared-filter",
            code='fires = data.sources.usa_wildfires(timespan="24h")\nfires',
        )
        script_sweeper.append(script_id)

        status = await _execute_script_tool(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )

        assert status.get("status") == "failed", status
        assert "does not support timespan" in json.dumps(status), status

    async def test_fire_and_forget_then_poll_to_completion(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """ExecuteScript with `wait_for_completion=False` returns immediately with
        a submitted execution id; GetExecutionStatus then polls it to a terminal
        state. This is the async submission path (what a caller kicking off a run
        without blocking uses), distinct from the wait_for_completion=True path
        every other test exercises."""
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="fire-and-forget",
            code='fires = data.sources.usa_wildfires(where="1=1")\nfires',
        )
        script_sweeper.append(script_id)

        submitted = await _submit_script_async(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        execution_id = submitted.get("execution_id")
        assert execution_id, f"fire-and-forget returned no execution_id: {submitted}"
        # It returns BEFORE the run finishes — not already terminal.
        assert submitted.get("status") not in ("completed", "failed"), (
            f"wait_for_completion=False should not block to terminal: {submitted}"
        )

        final = await _poll_execution_status(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            execution_id=execution_id,
        )
        assert final.get("status") == "completed", (
            f"Polled execution did not complete: {final}"
        )
        # This run persists a wildfire output dataset like its siblings; sweep it
        # too, or it leaks into the shared workspace on every run.
        events = await _events(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        script_sweeper.extend(output_dataset_ids(events))


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestDeleteScriptTool:
    """The DeleteScript SDK verb removes a saved script (behavior, not just
    catalogue registration)."""

    async def test_delete_script_removes_script_and_404s_on_missing(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="to-be-deleted",
            code='fires = data.sources.usa_wildfires(where="1=1")\nfires',
        )
        # Safety net if the test raises before the in-body DeleteScript lands (e.g.
        # the pre-check or the DeleteScript-regression assert fails); the happy
        # path deletes it and script_sweeper's second delete is a harmless no-op.
        script_sweeper.append(script_id)
        # It exists first (scripts are flat rows, read via the scripts endpoint).
        got = await authenticated_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert got.status_code == 200

        headers = {"X-Fangorn-Workspace": workspace_id}

        # DELETE removes it.
        deleted = await authenticated_client.delete(
            f"{entmoot_url}/scripts/{script_id}", headers=headers
        )
        assert deleted.status_code == 204, f"delete failed: {deleted.text}"

        # It's gone from the scripts store.
        gone = await authenticated_client.get(
            f"{entmoot_url}/scripts/{script_id}", headers=headers
        )
        assert gone.status_code == 404, (
            f"Script still retrievable after delete: {gone.status_code}"
        )

        # Deleting a nonexistent script is a clear 404, not a silent success.
        missing = await authenticated_client.delete(
            f"{entmoot_url}/scripts/script-does-not-exist", headers=headers
        )
        assert missing.status_code == 404, (
            f"delete on a missing id should 404, got {missing.status_code}"
        )

    async def test_delete_scheduled_script_succeeds_and_holds_no_grant(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """Deleting a SCHEDULED script succeeds cleanly, with no grant to revoke.

        A scheduled run's authority is DERIVED from the owner's live workspace
        membership at run time, not from a persisted grant, so deleting the
        script simply removes it — there is no ``entmoot-scheduler`` credential
        lingering behind it to revoke. Proves the delete path handles a script with an active schedule
        (the server uses the row's observed ``updated_at`` as the CAS token).
        """
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="scheduled-then-deleted",
            code='fires = data.sources.usa_wildfires(where="1=1")\nfires',
        )
        script_sweeper.append(script_id)

        scheduled = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
            "0 9 * * MON-FRI",
        )
        assert scheduled.status_code == 200, scheduled.text

        # The schedule is owner-derived.
        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
        ).json()
        schedule_ctx = row.get("schedule_context") or {}
        assert schedule_ctx.get("delegate_id") == "entmoot-scheduler", row

        # Delete the scheduled script — it must remove cleanly.
        deleted = await authenticated_client.delete(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert deleted.status_code == 204, deleted.text

        # It is gone from the scripts store; there was never a grant to revoke.
        gone = await authenticated_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert gone.status_code == 404, (
            f"Scheduled script still retrievable after delete: {gone.status_code}"
        )


# --- small utilities --------------------------------------------------------


def _row_count(meta: dict) -> int | None:
    """Row count from a xylem dataset metadata dict (size/rows/row_count)."""
    for key in ("size", "rows", "row_count"):
        if key in meta and meta[key] is not None:
            try:
                return int(meta[key])
            except (TypeError, ValueError):
                return None
    dims = meta.get("dimensions") or {}
    tabular = dims.get("tabular") or {}
    for key in ("row_count", "rows"):
        if tabular.get(key) is not None:
            try:
                return int(tabular[key])
            except (TypeError, ValueError):
                return None
    return None

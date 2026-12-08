"""Capability tests for script persistence and lifecycle.

Cross-service, no mocks: Aspen (``SaveScript``/``DeleteScript`` tools) + Xylem
(the ``scripts`` table + ``/scripts`` REST). No LLM — SaveScript persists
agent-authored code as a flat script row; it does not generate anything, so
these tests don't touch Bedrock.

Scripts left the dataset catalogue in the flat-script rework: they live in the
dedicated ``xylem.scripts`` table and are read/scheduled/deleted via the
``/scripts`` endpoints, not ``/datasets``. These tests assert against those
endpoints, covering the full authoring contract: create, the row's persisted
fields (code/params/sdk_scopes/provenance), empty-code rejection, paginated list
summaries, retrieval by id, stable-id revisions, and the content-only upsert
that must never clobber a live schedule.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/aspen/test_script_lifecycle.py -v
"""

import asyncio
from uuid import uuid4

import httpx
import pytest
from fixtures import scripts

# The exact SDK scope set SaveScript grants (chat's exposed set: no ``ml``, plus
# ``capabilities`` and ``alerts``). Kept here so the persisted-fields test
# asserts the real contract; mirrors ``_DEFAULT_SDK_SCOPES`` in save_script.py.
#
# ``scripts`` is deliberately absent: a saved script must not reach the script
# lifecycle verbs, because nothing guards recursion (script A invoking B invoking
# A self-DDOSes the worker pool) and it could mint new cron work on every run.
# ``alerts`` IS present so a saved/scheduled script can declare its own state.
_EXPECTED_SDK_SCOPES = {
    "workspace",
    "data",
    "capabilities",
    "analytics",
    "geo",
    "spatial",
    "artifacts",
    "alerts",
    "tools",
}

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.timeout(300),
]

# A small, realistic script body the agent would author in execute_python and
# then persist with SaveScript: pull a source and aggregate it. Kept minimal —
# the lifecycle tests only create/schedule/retrieve the persisted script, they do
# not execute it, so the code just has to be non-empty and shaped like a real
# script (a trailing bare expression is the script's output).
_QUAKE_SCRIPT = (
    'quakes = data.sources.usgs_seismic_data(where="magnitude > 4.0")\n'
    "by_region = analytics.sql(\n"
    "    [quakes],\n"
    '    "SELECT region, COUNT(*) AS n FROM quakes GROUP BY region ORDER BY n DESC",\n'
    ")\n"
    "by_region"
)


@pytest.mark.flaky(reruns=3, reruns_delay=2)
@pytest.mark.usefixtures("require_entmoot", "require_xylem")
class TestScriptCreation:
    """Persisting agent-authored code via the SaveScript MCP tool."""

    async def test_save_script_persists_full_row(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """SaveScript persists authored code + metadata as a flat script row.

        Asserts the WHOLE authoring contract round-trips onto the stored row —
        not just id/code, but the params the run substitutes, the sdk_scopes the
        executor sandboxes to (chat's set: no ``ml``, includes ``capabilities``/
        ``alerts`` but not ``scripts``), and the provenance linking the row to
        the authoring run.
        A wrong scope set here is what silently breaks a saved script at execute
        time, so it is verified explicitly.
        """
        saved = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="gulf-of-aden-quake-summary",
            code=_QUAKE_SCRIPT,
            description="Summarize seismic events by region",
            params={"min_magnitude": 4.0},
        )
        script_sweeper.append(saved["id"])

        assert saved["id"].startswith("script-")
        assert saved["workspace_id"] == workspace_id
        assert saved["code"] == _QUAKE_SCRIPT
        assert saved["name"] == "gulf-of-aden-quake-summary"

        # Re-read the stored row (not just the write echo) and assert every
        # authoring field persisted.
        stored = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{saved['id']}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
        ).json()
        assert stored["params"] == {"min_magnitude": 4.0}
        assert set(stored["sdk_scopes"]) == _EXPECTED_SDK_SCOPES
        assert (
            "ml" not in stored["sdk_scopes"]
        )  # chat can't author ml; neither can a script
        assert stored["provenance"] is not None
        # sdk_version is stamped on every save — it is what lets the scheduler say
        # "this script predates a breaking SDK change". source_execution_id is only
        # set when a RUN authored the script (the SDK path stamps its execution id),
        # so a REST-seeded script legitimately has none.
        assert stored["provenance"].get("sdk_version")
        # A fresh (unscheduled) script starts disabled.
        assert stored["schedule_enabled"] is False

    async def test_save_script_rejects_empty_code(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """SaveScript refuses empty code before any HTTP write.

        The tool's contract is "persist code that already ran"; an empty body is
        an authoring mistake and must fail fast, not create a broken row.
        """
        response = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            json={
                "id": f"script-{uuid4().hex}",
                "name": "empty",
                "code": "   ",
                "description": "nothing",
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        # 422: `code` has min_length=1, and a whitespace-only body is an authoring
        # mistake that must fail fast rather than create a row that can never run.
        assert response.status_code == 422, (
            f"blank code should be rejected, got {response.status_code}"
        )


@pytest.mark.flaky(reruns=3, reruns_delay=2)
@pytest.mark.usefixtures("require_entmoot", "require_xylem")
class TestScriptDiscovery:
    """Scripts are discoverable in the workspace's scripts listing + by id."""

    async def test_saved_script_appears_in_listing(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A saved script is listed by ``GET /scripts`` (its workspace)."""
        saved = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="california-wildfires",
            code='fires = data.sources.usa_wildfires(where="1=1")\nfires',
            description="Analyze wildfire events in California",
        )
        script_id = saved["id"]
        script_sweeper.append(script_id)
        # Walk every page rather than bounding one. A freshly-saved, never-run
        # script sorts LAST (most-recently-run first, never-run by name), and
        # `limit` is capped at 100, so a single page is never a guarantee on the
        # shared analyst workspace. This assert only kept passing because
        # "california-wildfires" starts with a 'c' and won the alphabetical tail;
        # siblings using "scheduled-"/"seattle-" failed deterministically.
        found_ids = [
            s["id"]
            for s in await scripts.list_all_script_summaries(
                authenticated_client, entmoot_url, workspace_id
            )
        ]
        assert script_id in found_ids, (
            f"Script {script_id} not in listing ({len(found_ids)} rows)"
        )

    async def test_scripts_retrievable_by_id(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """A saved script is retrievable by id via ``GET /scripts/{id}``."""
        saved = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="strait-of-hormuz-seismic",
            code=_QUAKE_SCRIPT,
            description="Monitor seismic events near shipping lanes",
        )
        script_id = saved["id"]
        script_sweeper.append(script_id)
        get_response = await authenticated_client.get(
            f"{entmoot_url}/scripts/{script_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert get_response.status_code == 200
        meta = get_response.json()
        assert meta["id"] == script_id
        assert meta["code"] == _QUAKE_SCRIPT

    async def test_list_scripts_tool_finds_saved_scripts_by_name(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """The ListScripts MCP tool returns the workspace's saved scripts so the
        agent finds an existing one (by name → id) instead of re-authoring it.

        Root-cause guard for the live duplicate-explosion: the sandbox had no
        discovery verb, so ``scripts.list()`` AttributeError'd and the agent
        'recreated' the script. Here: save two, then ListScripts must return both
        with their ids, and a name match must resolve to exactly the right id.
        """
        # Unique-scoped names: keying `by_name` on fixed names lets a leaked or
        # concurrent same-named row from another run win the last-wins collapse,
        # flaking the id equality below.
        suffix = uuid4().hex[:8]
        names = (f"hormuz-transits-{suffix}", f"aden-transits-{suffix}")
        saved_ids = {}
        for name in names:
            saved = await scripts.save_script_rest(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                name=name,
                code=_QUAKE_SCRIPT,
            )
            saved_ids[name] = saved["id"]
            script_sweeper.append(saved["id"])

        # Resolve each by exact name, which is the lookup a save-by-name flow does
        # (?name= returns the single most-recently-EDITED match).
        for name in names:
            response = await authenticated_client.get(
                f"{entmoot_url}/scripts",
                params={"name": name},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 200, response.text
            items = response.json()["items"]
            assert [s["id"] for s in items] == [saved_ids[name]], (
                f"name lookup for {name!r} did not resolve to the saved id: {items}"
            )

    async def test_list_summaries_include_schedule_state_but_not_credentials(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """User listings expose schedule state without delegation credentials."""
        unscheduled_id = (
            await scripts.save_script_rest(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                name="unscheduled-quakes",
                code=_QUAKE_SCRIPT,
                description="not scheduled",
            )
        )["id"]
        scheduled_id = (
            await scripts.save_script_rest(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                name="scheduled-quakes",
                code=_QUAKE_SCRIPT,
                description="scheduled",
            )
        )["id"]
        script_sweeper.append(unscheduled_id)
        script_sweeper.append(scheduled_id)

        sched = await scripts.set_schedule_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            scheduled_id,
            "0 9 * * MON-FRI",
        )
        assert sched.status_code == 200, sched.text

        # Walk every page: a never-run script sorts to the TAIL of
        # `last_run_at DESC NULLS LAST, name ASC`, and `limit` is capped at 100,
        # so on the shared analyst workspace (240 scripts) both of these names
        # fall off page 1 deterministically. See list_all_script_summaries.
        summaries = await scripts.list_all_script_summaries(
            authenticated_client, entmoot_url, workspace_id
        )
        by_id = {row["id"]: row for row in summaries}
        for expected in (scheduled_id, unscheduled_id):
            assert expected in by_id, (
                f"saved script {expected} missing from the full paginated "
                f"listing ({len(summaries)} rows) — a real persistence or "
                f"projection failure, not a paging artifact"
            )
        assert by_id[scheduled_id]["schedule_enabled"] is True
        assert by_id[unscheduled_id]["schedule_enabled"] is False
        assert "schedule_context" not in by_id[scheduled_id]


@pytest.mark.flaky(reruns=3, reruns_delay=2)
@pytest.mark.usefixtures("require_entmoot", "require_xylem")
class TestScriptRevision:
    """The revise flow updates an existing script through ``SaveScript``."""

    async def test_resave_edited_script_preserves_id(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """Re-saving edited code updates the retrievable script in place."""
        original = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="seattle-fire-stations",
            code='stations = data.sources.usa_wildfires(where="1=1")\nstations',
            description="Find fire stations near Seattle",
        )
        original_id = original["id"]
        script_sweeper.append(original_id)

        # Re-save under the SAME id: this is the revise flow, and reusing the id is
        # what makes it an update rather than a second card.
        revised = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=original_id,
            name="seattle-fire-stations",
            code=(
                'stations = data.sources.usa_wildfires(where="1=1")\n'
                "summary = analytics.sql(\n"
                "    [stations],\n"
                '    "SELECT COUNT(*) AS n FROM stations",\n'
                ")\n"
                "summary"
            ),
            description="Find fire stations near Seattle and count them",
        )
        assert revised["id"] == original_id

        stored = await authenticated_client.get(
            f"{entmoot_url}/scripts/{original_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert stored.status_code == 200
        row = stored.json()
        assert row["code"] == revised["code"]
        assert row["description"] == "Find fire stations near Seattle and count them"
        # Full walk, not page 1: this asserts a re-save UPDATES in place rather
        # than inserting a duplicate, so a paging miss would read as "the row
        # vanished" (len 0) and an off-page duplicate would be invisible (len 1).
        # Both directions need the complete listing to mean anything.
        summaries = await scripts.list_all_script_summaries(
            authenticated_client, entmoot_url, workspace_id
        )
        matching = [item for item in summaries if item["id"] == original_id]
        assert len(matching) == 1, (
            f"expected exactly one row for {original_id} after a re-save, found "
            f"{len(matching)} across {len(summaries)} listed scripts"
        )


@pytest.mark.flaky(reruns=3, reruns_delay=2)
# Gated on entmoot, not xylem: every call in this class is against entmoot's
# /scripts surface. The old gate meant the class RAN (and hard-failed on connection
# errors) when entmoot was down, and SKIPPED when xylem — which it never touches —
# was down.
@pytest.mark.usefixtures("require_entmoot")
class TestScriptUpsertPreservesSchedule:
    """A content re-write must never disturb a live schedule.

    ``POST /scripts`` is content-only: the scheduler owns cron/enabled/context
    via ``PATCH /scripts/{id}/schedule``. Re-posting the SAME id (editing code)
    must leave the schedule + its delegation context intact — otherwise editing a
    scheduled script would silently unschedule it and orphan the Warden grant.
    ``SaveScript`` uses this same upsert contract for stable-id revisions; this
    test exercises the Xylem boundary directly against the real table.
    """

    async def test_rewrite_same_id_keeps_schedule(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        script_sweeper: list[str],
    ) -> None:
        script_id = f"script-{uuid4().hex}"
        headers = {"X-Fangorn-Workspace": workspace_id}
        script_sweeper.append(script_id)

        create = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            headers=headers,
            json={
                "id": script_id,
                "name": "upsert-test",
                "code": "x = 1\nx",
                "description": "v1",
            },
        )
        assert create.status_code in (200, 201), create.text

        # Schedule it (schedule fields + a delegation context land on the row).
        patched = await authenticated_client.patch(
            f"{entmoot_url}/scripts/{script_id}/schedule",
            headers=headers,
            # Only cron + timezone: the server mints the script-scoped delegation
            # grant and builds the context. The caller used to supply both, plus an
            # expected_grant_id for the CAS — that lifecycle is server-owned now.
            json={"cron_schedule": "0 9 * * *", "schedule_timezone": "UTC"},
        )
        assert patched.status_code == 200, patched.text

        # Re-post the SAME id with edited code (a content-only write).
        rewrite = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            headers=headers,
            json={
                "id": script_id,
                "name": "upsert-test",
                "code": "x = 2\nx",
                "description": "v2",
            },
        )
        assert rewrite.status_code in (200, 201), rewrite.text

        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()
        # Content updated ...
        assert row["code"] == "x = 2\nx"
        assert row["description"] == "v2"
        # ... schedule preserved.
        assert row["schedule_enabled"] is True
        assert row["cron_schedule"] == "0 9 * * *"
        # The whole delegated identity survives, not just the grant id — an upsert
        # that dropped any of it would leave a schedule the scheduler cannot mint a
        # token for. The grant id is server-generated, so assert its SHAPE and the
        # binding, not a value the test chose.
        ctx = row["schedule_context"]
        assert ctx["resource_id"] == script_id
        assert ctx["workspace_id"] == workspace_id
        assert ctx["resource_type"] == "script"
        assert ctx["delegate_id"] == "entmoot-scheduler"
        assert set(ctx["scopes"]) == {"read", "execute"}


@pytest.mark.usefixtures("require_entmoot", "require_xylem")
class TestScriptViewportContract:
    """The server-computed fields the scripts viewport renders.

    The frontend is a pure renderer (application logic lives in the backend), so
    the ``next_run_at`` (croniter), the plain-English ``steps`` (AST summary), and
    the most-recently-run-first list order are all computed by xylem and asserted
    here against the live endpoints — the UI just displays what these return.
    """

    async def test_get_returns_server_computed_next_run_and_steps(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        script_sweeper: list[str],
    ) -> None:
        script_id = f"script-{uuid4().hex}"
        headers = {"X-Fangorn-Workspace": workspace_id}
        script_sweeper.append(script_id)

        create = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            headers=headers,
            json={
                "id": script_id,
                "name": "viewport-fields",
                # A fetch + SQL body → recognizable plain-English steps.
                "code": _QUAKE_SCRIPT,
                "description": "steps + next_run",
            },
        )
        assert create.status_code in (200, 201), create.text
        scheduled = await authenticated_client.patch(
            f"{entmoot_url}/scripts/{script_id}/schedule",
            headers=headers,
            # Cron + timezone only: the server mints the grant and builds the
            # delegation context. Sending them was harmless (extras are ignored)
            # but implied a contract the caller no longer owns.
            json={"cron_schedule": "0 9 * * *", "schedule_timezone": "UTC"},
        )
        # Assert the write, or a rejected schedule shows up later as a confusing
        # "next_run_at is None" instead of the 422 it actually was.
        assert scheduled.status_code == 200, scheduled.text

        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()
        # next_run_at is server-computed from the cron (aware ISO timestamp).
        assert row.get("next_run_at"), f"expected a computed next_run_at: {row}"
        # steps are a deterministic plain-English summary of the code (no Python
        # in the UI). The QUAKE script fetches a source then runs SQL.
        steps = row.get("steps") or []
        assert steps, f"expected non-empty steps for a fetch+SQL script: {row}"
        joined = " ".join(steps).lower()
        assert "usgs_seismic_data" in joined or "fetch" in joined, steps
        assert any("sql" in s.lower() for s in steps), steps

    async def test_get_returns_the_dataflow_graph_for_the_diagram(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        script_sweeper: list[str],
    ) -> None:
        """The viewport's Flow diagram is a SERVER-computed graph.

        The response carries nodes (label + kind + call + line) and edges that
        follow real variable dataflow, so the UI draws the picture without
        parsing Python. Here: fetch -> sql -> report must chain n1->n2->n3.
        """
        script_id = f"script-{uuid4().hex}"
        headers = {"X-Fangorn-Workspace": workspace_id}
        script_sweeper.append(script_id)
        create = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            headers=headers,
            json={
                "id": script_id,
                "name": "graph-shape",
                "code": (
                    'fires = data.sources.usa_wildfires(where="1=1")\n'
                    'summary = analytics.sql([fires], "SELECT COUNT(*) FROM t")\n'
                    "reports.create([summary])"
                ),
            },
        )
        assert create.status_code in (200, 201), create.text

        graph = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()["graph"]

        assert [n["kind"] for n in graph["nodes"]] == [
            "source",
            "transform",
            "report",
        ], graph
        ids = [n["id"] for n in graph["nodes"]]
        assert [(e["source"], e["target"]) for e in graph["edges"]] == [
            (ids[0], ids[1]),
            (ids[1], ids[2]),
        ], graph
        # Every node carries what the diagram renders.
        for node in graph["nodes"]:
            assert node["label"] and node["call"] and node["line"] >= 1, node

    async def test_unscheduled_script_has_null_next_run(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        script_sweeper: list[str],
    ) -> None:
        script_id = f"script-{uuid4().hex}"
        headers = {"X-Fangorn-Workspace": workspace_id}
        script_sweeper.append(script_id)
        create = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            headers=headers,
            json={"id": script_id, "name": "no-schedule", "code": "x = 1\nx"},
        )
        assert create.status_code in (200, 201), create.text
        row = (
            await authenticated_client.get(
                f"{entmoot_url}/scripts/{script_id}", headers=headers
            )
        ).json()
        # No cron → no next run to compute.
        assert row.get("next_run_at") is None, row

    async def test_list_orders_most_recently_run_first(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """The list is ordered by the backend (most-recently-run first, never-run
        last) so the UI renders it as-received. Two scripts, one run, must sort
        the run one ahead of the never-run one.

        The run is stamped by *actually executing* one script: there is no
        telemetry endpoint to POST instead, because the worker writes the stamp
        straight to the store now. Going through a real run is also the point —
        it covers the whole chain (worker finishes, stamps last_run_at, the list
        re-orders) rather than just the SQL, which ``test_postgres_scripts``
        already pins.
        """
        headers = {"X-Fangorn-Workspace": workspace_id}
        ran_id = f"script-{uuid4().hex}"
        never_id = f"script-{uuid4().hex}"
        script_sweeper.extend([ran_id, never_id])
        for sid, name in ((ran_id, "has-run"), (never_id, "never-run")):
            r = await authenticated_client.post(
                f"{entmoot_url}/scripts",
                headers=headers,
                json={"id": sid, "name": name, "code": "x = 1\nx"},
            )
            assert r.status_code in (200, 201), r.text
        # Run exactly one of them; the worker stamps last_run_at on success.
        status = await scripts.run_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            ran_id,
        )
        assert status.get("status") == "completed", f"run did not complete: {status}"
        # mark_script_run is best-effort and fires after the terminal event, so
        # poll for the stamp rather than assuming it has landed.
        for _ in range(15):
            row = (
                await authenticated_client.get(
                    f"{entmoot_url}/scripts/{ran_id}", headers=headers
                )
            ).json()
            if row.get("last_run_at"):
                break
            await asyncio.sleep(2.0)
        assert row.get("last_run_at"), f"worker never stamped last_run_at: {row}"

        # Walk ALL pages. This asserts a relative ORDER, so it needs both rows in
        # one list — and `never_id` is the most exposed row there is: never-run
        # scripts sort to the tail of `last_run_at DESC NULLS LAST, name ASC`,
        # `limit` is capped at 100, and the shared analyst workspace holds
        # hundreds. The concatenated pages preserve the server's ordering, so
        # index comparison stays valid across the walk.
        listing = await scripts.list_all_script_summaries(
            authenticated_client, entmoot_url, workspace_id
        )
        ids = [s["id"] for s in listing]
        assert ran_id in ids and never_id in ids, (
            f"expected both {ran_id} and {never_id} in the full listing "
            f"({len(ids)} rows)"
        )
        # The run-stamped script sorts ahead of the never-run one.
        assert ids.index(ran_id) < ids.index(never_id), (
            f"expected {ran_id} (has last_run_at) before {never_id}: {ids}"
        )

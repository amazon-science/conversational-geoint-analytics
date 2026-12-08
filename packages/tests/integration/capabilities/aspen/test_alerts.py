"""Capability tests for declared-state alerts — the real end-to-end loop.

Unit tests prove the pieces in isolation (the store's SQL, the route's auth, the
namespace's preview/persist branch) with mocked boundaries. This proves they are
*wired together*: a real saved script whose body calls ``alerts.alarm(...)`` runs
through the executor → the ``alerts`` SDK namespace → the in-process
``SetAlertState`` handler → ``entmoot.alerts``, and the monitor then shows up in
the exact REST endpoints the UI reads (``GET /alerts``, ``GET /alerts/feed``,
``GET /alerts/{id}``)
with server-authoritative state. If these pass, the feature works; if they fail,
a real seam is broken.

No LLM: the scripts are hand-frozen deterministic code driven through
SaveScript → ExecuteScript, so the alert state is a fixed function of the run.

Two facts shape the test design:
* A monitor is keyed by ``(workspace, script_id, name)``. Each test uses a UNIQUE
  monitor name so a shared workspace can't cross-match another test's monitor,
  and RECOVERY runs the SAME saved script twice (with parameter_overrides) so it
  transitions the one monitor rather than minting a second.
* Deleting a script does NOT cascade to its monitors, so each test sweeps the
  monitor it created by id.

Run with:
    make dev && make port-forward
    uv run pytest \
      packages/tests/integration/capabilities/aspen/test_alerts.py -v
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import httpx
import pytest
from fixtures import scripts

# No ``pytest.mark.llm``: the scripts are hand-frozen deterministic code driven
# through SaveScript → ExecuteScript, and the SCRIPT executor runs in the sandbox
# with no Bedrock call (the module docstring's "No LLM"). The ``llm`` marker means
# "requires AWS Bedrock credentials" and is skipped under ``SKIP_LLM_TESTS=true``,
# so tagging it llm would silently drop the ONLY end-to-end coverage of the
# declared-state chain (executor → alerts SDK → SetAlertState → entmoot.alerts)
# from exactly the no-LLM lane a deterministic capability test belongs in.
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.timeout(300),
]


# --- scripts that DECLARE their own alert state -----------------------------


def _alarm_script(monitor: str) -> str:
    """A deterministic script that counts the wildfires source and declares
    ``monitor`` in ALARM with the count as inline evidence + the fetched dataset
    as the lineage source. Always alarms (count > 0).

    No trailing bare expression: declared-state alerts carry evidence INLINE
    (``details=``) rather than persisting an evidence dataset, so the run leaves
    no catalogued output to leak into the shared workspace. Lineage still rides
    on ``sources=[fires]`` (the fetched source's id), which is what the detail
    endpoint's ``source_dataset_ids`` reads.
    """
    return (
        'fires = data.sources.usa_wildfires(where="1=1")\n'
        "counted = fires.sql(f'SELECT COUNT(*) AS n FROM {fires.table_name}')\n"
        "n = int(counted.head()['n'][0])\n"
        f"alerts.alarm({monitor!r}, reason=f'{{n}} active fires', "
        "details={'count': n}, sources=[fires])\n"
    )


def _stateful_script(monitor: str) -> str:
    """A script whose declared state is a $params value, so the SAME saved
    script transitions the SAME monitor across runs (alarm → ok) via
    parameter_overrides — the only correct way to test a transition, since a
    monitor is keyed by (script_id, name)."""
    return (
        'fires = data.sources.usa_wildfires(where="1=1")\n'
        "counted = fires.sql(f'SELECT COUNT(*) AS n FROM {fires.table_name}')\n"
        "n = int(counted.head()['n'][0])\n"
        f"alerts.set({monitor!r}, $params.state, reason=f'{{n}} active fires', "
        "details={'count': n}, sources=[fires])\n"
    )


def _alarm_or_clear_script(monitor: str) -> str:
    """One script that either alarms or clears ``monitor`` based on
    ``$params.action`` — so BOTH operations run under the SAME script_id (a
    monitor is keyed by (script_id, name), so clear must come from the script
    that declared it). action='alarm' declares; action='clear' retires."""
    return (
        'fires = data.sources.usa_wildfires(where="1=1")\n'
        "if $params.action == 'clear':\n"
        f"    alerts.clear({monitor!r})\n"
        "else:\n"
        "    counted = fires.sql(f'SELECT COUNT(*) AS n FROM {fires.table_name}')\n"
        "    n = int(counted.head()['n'][0])\n"
        f"    alerts.alarm({monitor!r}, reason=f'{{n}} active fires', "
        "details={'count': n}, sources=[fires])\n"
    )


def _nothing_found_script(monitor: str) -> str:
    """A watch whose SQL filter matches nothing.

    The first SQL selects zero rows, so its result is a ``status=empty``
    dataset that still knows its columns. The second SQL reads THAT dataset: it
    must read as an empty table, count 0, and let the script declare ``ok``.

    Filtering in SQL, not at the source, is deliberate: a connector query that
    matches nothing records no columns, so it has no table to read and a tool
    handed it is refused with ``DATASET_EMPTY``.

    Both SQL results are catalogued; the test sweeps them from the run's
    events and checks they ride on the monitor as ``sources=``.
    """
    return (
        'fires = data.sources.usa_wildfires(where="1=1")\n'
        "none = fires.sql(f'SELECT * FROM {fires.table_name} WHERE 1=0')\n"
        "empty = none.attrs['dataset']\n"
        "counted = analytics.sql([empty], f'SELECT COUNT(*) AS n FROM "
        "{empty.table_name}')\n"
        "n = int(counted['n'][0])\n"
        f"alerts.ok({monitor!r}, reason=f'{{n}} matching fires', "
        "details={'count': n}, sources=[empty, counted.attrs['dataset']])\n"
    )


def _read_back_script(monitor: str) -> str:
    """Declare ``monitor`` then read it back with ``alerts.get``, printing what
    the read returned. No data source: this isolates the read verb."""
    return (
        f"alerts.alarm({monitor!r}, reason='read-back probe')\n"
        f"found = alerts.get({monitor!r})\n"
        "print('GET_COUNT', len(found))\n"
        "print('GET_STATE', found[0].state, found[0].reason)\n"
        "print('GET_MISSING', len(alerts.get('no-such-monitor')))\n"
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
    """Persist a script and return its id (entmoot REST)."""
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


async def _run(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    script_id: str,
    parameter_overrides: dict | None = None,
) -> dict:
    """Run a saved script to completion and return its terminal status.

    Enqueue-then-poll: ``ExecuteScript(wait_for_completion=True)`` is gone, since
    the tool used to block inside the agent's turn polling over HTTP.
    """
    return await scripts.run_script_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        script_id,
        parameter_overrides=parameter_overrides,
    )


async def _get_alerts(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    *,
    max_pages: int = 40,
) -> list[dict]:
    """Every monitor in the workspace, walking the cursor to the end.

    ``GET /alerts`` paginates (``limit`` defaults to 50, max 100) and orders
    alarming-first, so a single page cannot be assumed to contain a test's
    uniquely-named monitor: these tests run in the shared analyst home
    workspace, where concurrent capability tests and ``@flaky`` reruns can push
    a just-created monitor past page 1 and make ``_monitor_by_name`` return
    ``None`` even though the monitor exists. Follow ``has_more``/``next_cursor``
    to exhaustion, mirroring the UI client (``entmoot.ts:listAlerts``) and the
    sibling ``list_all_script_summaries`` helper. ``max_pages`` bounds the walk so
    a pagination bug fails loudly instead of hanging the suite.
    """
    items: list[dict] = []
    cursor: str | None = None
    for _ in range(max_pages):
        params: dict[str, object] = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        resp = await client.get(
            f"{entmoot_url}/alerts",
            headers={
                "X-Fangorn-Workspace": workspace_id,
                "Authorization": f"Bearer {auth_token}",
            },
            params=params,
            timeout=20.0,
        )
        assert resp.status_code == 200, f"GET /alerts failed: {resp.text}"
        body = resp.json()
        items.extend(body.get("items", []))
        cursor = body.get("next_cursor")
        if not body.get("has_more") or not cursor:
            return items
    raise AssertionError(
        f"alert listing did not terminate within {max_pages} pages "
        f"({len(items)} rows) — suspect a pagination bug, not a workspace this large"
    )


async def _get_feed(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
) -> list[dict]:
    """The caller's undismissed alarming monitors, at the widest page available.

    Unlike ``GET /alerts``, the feed has no cursor — only ``limit`` (default 50,
    max 100) — so it cannot be drained the way ``_get_alerts`` drains its pages.
    Ask for the maximum instead: these tests run in the shared analyst home
    workspace, and a default-50 window is narrow enough that concurrent
    capability tests could push a just-declared monitor out of it and fail a
    membership assertion for a monitor that is really there.

    The feed is much narrower than ``/alerts`` to begin with — scoped to this
    principal AND to monitors currently in alarm and undismissed — so 100 is a
    real ceiling here, not a hopeful one.
    """
    resp = await client.get(
        f"{entmoot_url}/alerts/feed",
        params={"limit": 100},
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
        timeout=20.0,
    )
    assert resp.status_code == 200, f"GET /alerts/feed failed: {resp.text}"
    return resp.json()


def _find(monitors: list[dict], name: str) -> dict | None:
    return next((m for m in monitors if m.get("name") == name), None)


async def _monitor_by_name(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    name: str,
) -> dict | None:
    return _find(await _get_alerts(client, entmoot_url, workspace_id, auth_token), name)


# --- tests ------------------------------------------------------------------


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden")
class TestDeclaredStateAlerts:
    """A script declares state; it surfaces through the real REST endpoints."""

    async def test_script_alarm_creates_a_monitor_the_api_serves(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """A run that calls ``alerts.alarm(...)`` produces a real ``xylem.alerts``
        row that GET /alerts returns in alarm state, carrying the reason and the
        script id — the full executor → SDK → roots tool → xylem chain."""
        monitor = f"wildfire-watch-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfire-alarm",
            code=_alarm_script(monitor),
        )
        script_sweeper.append(script_id)
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", (
            f"Alarm-declaring script did not complete: {status}"
        )

        found = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        assert found is not None, f"No '{monitor}' monitor after the alarm run"
        alert_sweeper.append(found["id"])
        # State is server-authoritative and bound to the declaring script.
        assert found["state"] == "alarm", f"Monitor not alarming: {found}"
        assert found["script_id"] == script_id
        assert "active fires" in found["reason"]

    async def test_alarming_monitor_appears_in_the_feed_with_evidence(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """The alarming monitor is in the caller's derived feed, and its detail
        endpoint carries the inline evidence + lineage source the script attached
        — proving details/source_dataset_ids survive the whole round trip."""
        monitor = f"wildfire-watch-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfire-feed",
            code=_alarm_script(monitor),
        )
        script_sweeper.append(script_id)
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", status

        found = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        assert found is not None
        alert_id = found["id"]
        alert_sweeper.append(alert_id)

        feed = await _get_feed(
            authenticated_client, entmoot_url, workspace_id, auth_token
        )
        assert _find(feed, monitor) is not None, (
            f"Alarming monitor missing from the feed: {[m['name'] for m in feed]}"
        )

        detail = (
            await authenticated_client.get(
                f"{entmoot_url}/alerts/{alert_id}",
                headers={
                    "X-Fangorn-Workspace": workspace_id,
                    "Authorization": f"Bearer {auth_token}",
                },
                timeout=20.0,
            )
        ).json()
        # Evidence rides inline (no dataset persisted to hold it), and the run's
        # lineage is reachable.
        assert detail["details"].get("count") is not None, (
            f"Evidence 'count' missing from detail: {detail}"
        )
        assert detail["source_dataset_ids"], (
            f"No lineage source recorded on the monitor: {detail}"
        )
        assert detail["last_execution_id"], "Monitor not linked to its run's lineage"

    async def test_acknowledge_clears_the_feed_without_changing_state(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """Dismissing an alarming monitor removes it from the caller's feed while
        leaving it on the monitoring wall (still alarm) — the derived-feed
        contract the notification bell depends on."""
        monitor = f"wildfire-watch-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfire-ack",
            code=_alarm_script(monitor),
        )
        script_sweeper.append(script_id)
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        assert status.get("status") == "completed", status

        found = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        assert found is not None
        alert_id = found["id"]
        alert_sweeper.append(alert_id)

        ack = await authenticated_client.post(
            f"{entmoot_url}/alerts/{alert_id}/acknowledge",
            headers={
                "X-Fangorn-Workspace": workspace_id,
                "Authorization": f"Bearer {auth_token}",
            },
            timeout=15.0,
        )
        assert ack.status_code == 204, f"acknowledge failed: {ack.text}"

        feed = await _get_feed(
            authenticated_client, entmoot_url, workspace_id, auth_token
        )
        assert _find(feed, monitor) is None, (
            f"Acknowledged monitor still in the feed: {[m['name'] for m in feed]}"
        )
        # Still on the wall, still alarming — dismissal is per-user, not a state
        # change.
        wall = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        assert wall is not None and wall["state"] == "alarm", (
            f"Acknowledge should not change monitor state: {wall}"
        )

    async def test_recovery_transitions_the_same_monitor_and_clears_the_feed(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """Running the SAME saved script twice — alarm then ok, via
        parameter_overrides — transitions the ONE monitor (same id) and drops it
        from the feed. Proves a monitor is addressed by (script, name) across
        runs, not minted anew, and that ``alerts.ok`` clears the feed."""
        monitor = f"wildfire-watch-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfire-recover",
            code=_stateful_script(monitor),
            params={"state": "alarm"},
        )
        script_sweeper.append(script_id)

        # Run 1: alarm (saved default).
        assert (
            await _run(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                script_id=script_id,
            )
        ).get("status") == "completed"
        before = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        # Register for teardown up front, BEFORE the state assert: if the monitor
        # exists but isn't exactly alarm (possible under @flaky against the live
        # source), a bare state assert would raise before we recorded the id and
        # leak the alarming monitor into the shared workspace.
        assert before is not None, before
        alert_id = before["id"]
        alert_sweeper.append(alert_id)
        assert before["state"] == "alarm", before

        # Run 2: SAME script, overridden to ok → transitions the same monitor.
        assert (
            await _run(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                script_id=script_id,
                parameter_overrides={"state": "ok"},
            )
        ).get("status") == "completed"

        recovered = None
        for _ in range(10):
            recovered = await _monitor_by_name(
                authenticated_client, entmoot_url, workspace_id, auth_token, monitor
            )
            if recovered and recovered["state"] == "ok":
                break
            await asyncio.sleep(1.0)

        assert recovered is not None and recovered["state"] == "ok", (
            f"Monitor did not recover to ok: {recovered}"
        )
        # Same id — transitioned, not re-created.
        assert recovered["id"] == alert_id, (
            f"Recovery minted a new monitor: {alert_id} -> {recovered['id']}"
        )
        feed = await _get_feed(
            authenticated_client, entmoot_url, workspace_id, auth_token
        )
        assert _find(feed, monitor) is None, (
            f"Recovered (ok) monitor should not be in the feed: "
            f"{[m['name'] for m in feed]}"
        )

    async def test_script_clear_retires_the_monitor(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """A script that first alarms a monitor, then (in a later run of the SAME
        script) calls ``alerts.clear(name)``, removes it entirely from
        ``GET /alerts`` — the script-facing delete (AC1's 'deletes an alert with
        no tools.call'). Both runs use one script id because a monitor is keyed
        by (script_id, name)."""
        monitor = f"wildfire-watch-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="wildfire-clear",
            code=_alarm_or_clear_script(monitor),
            params={"action": "alarm"},
        )
        script_sweeper.append(script_id)

        # Run 1: alarm (saved default) — the monitor exists.
        assert (
            await _run(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                script_id=script_id,
            )
        ).get("status") == "completed"
        found = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        assert found is not None
        # If clear fails, the monitor leaks — register it for teardown up front.
        alert_sweeper.append(found["id"])

        # Run 2: SAME script overridden to clear — retires the same monitor.
        assert (
            await _run(
                authenticated_client,
                entmoot_url,
                workspace_id,
                auth_token,
                script_id=script_id,
                parameter_overrides={"action": "clear"},
            )
        ).get("status") == "completed"

        gone = None
        for _ in range(10):
            gone = await _monitor_by_name(
                authenticated_client, entmoot_url, workspace_id, auth_token, monitor
            )
            if gone is None:
                break
            await asyncio.sleep(1.0)
        assert gone is None, f"Monitor still present after alerts.clear: {gone}"

    async def test_watch_that_finds_nothing_completes_and_declares_ok(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """SQL over a zero-row result reads an empty table, so a watch
        whose filter matches nothing completes on its first run and is ok."""
        monitor = f"empty-watch-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="empty-watch",
            code=_nothing_found_script(monitor),
        )
        script_sweeper.append(script_id)
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        # Sweep what the run catalogued BEFORE any assert, so a failing run
        # (the regression this guards) leaves nothing behind either.
        events = await authenticated_client.get(
            f"{entmoot_url}/executions/{status['execution_id']}/events",
            params={"format": "json"},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=20.0,
        )
        if events.status_code == 200:
            script_sweeper.extend(scripts.output_dataset_ids(events.json()))
        assert status.get("status") == "completed", (
            f"Watch over an empty result did not complete: {status}"
        )

        found = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        assert found is not None, f"No '{monitor}' monitor after the run"
        alert_sweeper.append(found["id"])
        detail = (
            await authenticated_client.get(
                f"{entmoot_url}/alerts/{found['id']}",
                headers={
                    "X-Fangorn-Workspace": workspace_id,
                    "Authorization": f"Bearer {auth_token}",
                },
                timeout=20.0,
            )
        ).json()
        assert found["state"] == "ok", f"Monitor not ok: {found}"
        assert found["reason"] == "0 matching fires"
        assert len(detail.get("source_dataset_ids") or []) == 2, (
            f"Expected both SQL results as sources: {detail}"
        )

    async def test_alerts_get_reads_back_the_declared_monitor(
        self,
        entmoot_url: str,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        alert_sweeper: list[str],
    ) -> None:
        """``alerts.get`` returns the stored monitor (real datetimes and all) and
        an empty list for an undeclared name, through the real store."""
        monitor = f"read-back-{uuid4().hex[:8]}"
        script_id = await _save_script(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="alerts-get-read-back",
            code=_read_back_script(monitor),
        )
        script_sweeper.append(script_id)
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id=script_id,
        )
        found = await _monitor_by_name(
            authenticated_client, entmoot_url, workspace_id, auth_token, monitor
        )
        # Register for cleanup BEFORE asserting: the script alarms first, so a
        # regression that fails the read would otherwise leak the monitor.
        if found is not None:
            alert_sweeper.append(found["id"])
        assert status.get("status") == "completed", status
        assert found is not None, f"No '{monitor}' monitor after the run"

        summary = status.get("output_summary") or ""
        assert "GET_COUNT 1" in summary, summary
        assert "GET_STATE alarm read-back probe" in summary, summary
        assert "GET_MISSING 0" in summary, summary

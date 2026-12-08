"""Integration tests for the Entmoot platform LLM admin write path.

Complements ``test_llm_admin.py`` (read paths, stale-revision 409, non-admin
403 on GET settings + POST refresh) with the mutating half of the surface:

    PUT  /admin/llm/settings          — a correct ``expected_revision`` applies
                                        and bumps the revision; ``model_policy``
                                        is retain-on-omit; clearing the chain
                                        requires ``confirm_clear``; fallbacks
                                        require a primary; a chain the stored
                                        governance policy denies is a 422
    GET  /admin/llm/settings/history  — every successful write appends an entry
    POST /admin/llm/models/refresh    — 202 + poll-to-terminal status contract
    all routes                        — 403 for a non-admin

Safety on the shared cluster: ``llm_settings`` is a platform-wide singleton, so
every successful write here replays the currently stored policy verbatim (a
semantic no-op for live routing) and the ``llm_settings_snapshot`` fixture
restores the pre-test policy in teardown, re-reading the current revision and
retrying on a concurrent 409 rather than clobbering another writer. The 422
cases write nothing — two are rejected by body validation and the governance one
by the route, both before any store call — and ``confirm_clear:
true`` with an actually-cleared chain is never sent. History rows added by the
replays are append-only audit by design (like Warden's audit log) — not
restorable and not leaked state. The discovery trigger is single-region only and
gated on ``SKIP_LLM_TESTS`` (it makes Entmoot call Bedrock): in a credentialed
environment the refresh regenerates an equivalent snapshot, and a
provider-error refresh carries the prior rows forward rather than demoting
them, so concurrent catalog readers stay coherent either way.

The whole module carries the ``llm`` marker for CI **leg placement**, not
because most of it touches Bedrock — see the ``pytestmark`` comment below.

Run with:
    make dev && make port-forward
    SKIP_LLM_TESTS=false uv run pytest \
        packages/tests/integration/components/entmoot/test_llm_admin_settings_write.py \
        -v
"""

import asyncio
import os
import time
import uuid
import warnings
from datetime import datetime
from typing import Any

import httpx
import pytest
from fixtures.auth import _resolve_workspace
from fixtures.services import GATEWAY_URL

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # LEG PLACEMENT, not Bedrock. CI ran `component and not llm` and
    # `component and llm` as two CONCURRENT matrix jobs against ONE cluster.
    # Every test here writes the platform-wide `llm_settings` singleton, and so
    # does components/entmoot/test_llm_mantle_invocation.py, which is
    # module-level `llm`: it promotes a Mantle primary and holds it across an
    # execution. Split across legs, this module's writes (and its snapshot
    # restore) revert that primary mid-execution and red an unrelated job. The
    # marker puts every writer of that singleton in the same leg, where pytest
    # runs them serially.
    #
    # Trade-off: `SKIP_LLM_TESTS=true` (and `-m "not llm"`) now skips this
    # module too, even though only the discovery-trigger test below reaches
    # Bedrock. Serial writes to a shared singleton are worth that.
    pytest.mark.llm,
    # Gate on Entmoot so an unhealthy Entmoot fails clearly (require_entmoot)
    # instead of surfacing as a confusing 503/connection-refused mid-test.
    pytest.mark.usefixtures("require_entmoot"),
]

# Bounded wait for the bootstrap-configured policy: well under the 120s
# per-test timeout, long enough to ride out a bootstrap finishing concurrently.
_POLICY_WAIT_SECONDS = 60.0
_POLICY_POLL_INTERVAL_SECONDS = 2.0

# Bounded retries for optimistic-concurrency writes: the policy is a
# platform-wide singleton, so a concurrent admin (another CI leg, a bootstrap
# re-run) can 409 any of our writes; re-read and retry, never clobber.
_WRITE_ATTEMPTS = 5

# Single-region discovery takes seconds to tens of seconds; stay under the
# 120s per-test timeout with margin for the 202 + polling round-trips.
_DISCOVERY_WAIT_SECONDS = 90.0
_DISCOVERY_POLL_INTERVAL_SECONDS = 2.0


def _policy_fields(settings: dict[str, Any]) -> dict[str, Any]:
    """The replayable policy content of an LLMSettings body."""
    return {
        "primary": settings["primary"],
        "fallbacks": settings["fallbacks"],
        "model_policy": settings["model_policy"],
    }


async def _get_settings(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
) -> dict[str, Any]:
    response = await client.get(
        f"{entmoot_url}/admin/llm/settings",
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 200, f"GET settings failed: {response.text}"
    return response.json()


async def _put_policy_with_retry(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    policy: dict[str, Any],
) -> dict[str, Any]:
    """PUT a policy under optimistic concurrency, retrying on concurrent 409s.

    Reads the current revision fresh on every attempt so a conflicting writer
    is never clobbered; returns the applied LLMSettings body.
    """
    last_conflict = "no attempt made"
    for _ in range(_WRITE_ATTEMPTS):
        current = await _get_settings(client, entmoot_url, workspace_id)
        response = await client.put(
            f"{entmoot_url}/admin/llm/settings",
            json={
                "expected_revision": current["revision"],
                **policy,
                "confirm_clear": policy["primary"] is None,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        if response.status_code == 200:
            return response.json()
        assert response.status_code == 409, (
            f"PUT settings failed non-concurrently: "
            f"{response.status_code} {response.text}"
        )
        last_conflict = response.text
    pytest.fail(
        f"PUT settings conflicted on all {_WRITE_ATTEMPTS} attempts "
        f"(last: {last_conflict})"
    )


@pytest.fixture(scope="module")
async def configured_llm_policy(auth_provider) -> None:
    """Fail once, clearly, when the LLM routing policy is not yet configured.

    Polls ``GET /admin/llm/settings`` until ``revision >= 1`` (the state
    ``configure-llm-policy.sh`` / ``setup:configure-llm-policy`` establishes)
    so dependent tests fail on their real assertions, never on the missing
    precondition. FAILS — never skips — at timeout: Entmoot is a core service,
    and an enabled-but-unconfigured environment must turn the run red.

    Module-scoped, so it owns its client, token, and workspace resolution
    rather than depending on the function-scoped ``admin_client`` /
    ``admin_workspace_id`` fixtures.
    """
    settings_url = f"{GATEWAY_URL}/entmoot/api/v1/admin/llm/settings"
    admin_token = await auth_provider.get_token("admin")

    async with httpx.AsyncClient(timeout=10.0) as client:
        workspace_id = await _resolve_workspace(client, admin_token, "admin")
        headers = {
            "Authorization": f"Bearer {admin_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        deadline = time.monotonic() + _POLICY_WAIT_SECONDS
        last_state = "no response received"
        while time.monotonic() < deadline:
            try:
                response = await client.get(settings_url, headers=headers)
            except httpx.HTTPError as exc:
                last_state = f"request error: {exc!r}"
            else:
                if response.status_code == 200:
                    revision = response.json().get("revision")
                    if isinstance(revision, int) and revision >= 1:
                        return
                    last_state = f"HTTP 200 with revision={revision!r}"
                else:
                    last_state = f"HTTP {response.status_code}: {response.text[:200]}"
            await asyncio.sleep(_POLICY_POLL_INTERVAL_SECONDS)

    pytest.fail(
        f"Platform LLM routing policy is not configured after "
        f"{_POLICY_WAIT_SECONDS:.0f}s (last state: {last_state}). Environment "
        f"bootstrap must store it via configure-llm-policy.sh "
        f"(setup:configure-llm-policy) before this suite runs."
    )


@pytest.fixture
async def llm_settings_snapshot(
    admin_client: httpx.AsyncClient,
    entmoot_url: str,
    admin_workspace_id: str,
    configured_llm_policy: None,
) -> dict[str, Any]:
    """Snapshot the platform routing policy and restore it after the test.

    Restoration re-reads the live revision and PUTs the snapshot policy back,
    tolerating a concurrent 409 by re-reading and retrying (bounded); when the
    live policy already equals the snapshot content, no restore write is made
    so the singleton's revision is not bumped needlessly. Runs even when the
    test body fails.

    A failed restore warns loudly instead of raising: ``_get_settings``'s
    assert and ``_put_policy_with_retry``'s ``pytest.fail`` would abort
    teardown as an error whose message says nothing about what stayed behind,
    and would mask the test's own failure. The warning names the leaked
    sentinel rules so the next run's operator knows exactly what to remove.
    """
    snapshot = await _get_settings(admin_client, entmoot_url, admin_workspace_id)

    yield snapshot

    try:
        current = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        if _policy_fields(current) != _policy_fields(snapshot):
            await _put_policy_with_retry(
                admin_client,
                entmoot_url,
                admin_workspace_id,
                _policy_fields(snapshot),
            )
    # `pytest.fail` raises `Failed`, which is not an `Exception` subclass, so it
    # is named explicitly; a bare BaseException would also eat CancelledError.
    except (Exception, pytest.fail.Exception) as exc:  # noqa: BLE001
        snapshot_rules = _policy_fields(snapshot)["model_policy"]["rules"]
        warnings.warn(
            f"llm_settings restore FAILED — the platform routing policy may "
            f"still carry this test's writes: {exc!r}. Expected rules to be "
            f"restored to {snapshot_rules!r}; remove any "
            f"'integration-test-write-path-*' sentinel rule by hand.",
            stacklevel=1,
        )


class TestLLMAdminWritePath:
    """Successful writes under optimistic concurrency (semantic no-ops)."""

    async def test_put_with_correct_revision_applies_and_bumps(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """A PUT carrying the current revision applies, bumps the revision, and
        the stored policy round-trips the submitted content.

        The submitted body must differ detectably from the stored one, or a
        server that ignored the body and only bumped a counter would pass. So
        the write appends one client-generated sentinel governance rule: its
        pattern is random (unguessable by an echoing server) and matches no
        real model id, and its action repeats the policy's ``default_action``,
        so every live routing decision on this shared cluster is unchanged.
        ``llm_settings_snapshot`` restores the sentinel-free policy after.
        """
        starting_revision = llm_settings_snapshot["revision"]
        snapshot_policy = llm_settings_snapshot["model_policy"]
        # rules is capped at 200 entries; the sentinel needs one free slot.
        assert len(snapshot_policy["rules"]) < 200
        sentinel_rule = {
            "model_id_pattern": f"integration-test-write-path-{uuid.uuid4().hex}",
            "action": snapshot_policy["default_action"],
        }
        submitted = {
            "primary": llm_settings_snapshot["primary"],
            "fallbacks": llm_settings_snapshot["fallbacks"],
            "model_policy": {
                **snapshot_policy,
                "rules": [*snapshot_policy["rules"], sentinel_rule],
            },
        }

        updated = await _put_policy_with_retry(
            admin_client,
            entmoot_url,
            admin_workspace_id,
            submitted,
        )

        # Revisions only increase; a concurrent writer may have advanced it
        # past exactly starting_revision + 1, but never to <= starting.
        assert updated["revision"] > starting_revision
        assert updated["primary"] == llm_settings_snapshot["primary"]
        assert updated["fallbacks"] == llm_settings_snapshot["fallbacks"]
        # The sentinel proves the body was applied, not echoed: the server
        # returns fully-populated rule objects, so compare the sentinel's
        # submitted fields and the untouched prefix of pre-existing rules.
        updated_rules = updated["model_policy"]["rules"]
        assert len(updated_rules) == len(snapshot_policy["rules"]) + 1
        assert updated_rules[:-1] == snapshot_policy["rules"]
        applied_sentinel = updated_rules[-1]
        assert (
            applied_sentinel["model_id_pattern"] == (sentinel_rule["model_id_pattern"])
        )
        assert applied_sentinel["action"] == sentinel_rule["action"]

        stored = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        assert stored["revision"] >= updated["revision"]
        assert stored["primary"] == llm_settings_snapshot["primary"]
        assert stored["fallbacks"] == llm_settings_snapshot["fallbacks"]
        assert stored["model_policy"]["rules"] == updated_rules

    async def test_write_appends_a_history_entry(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """A successful PUT appends an ``update`` entry recording the write's
        revision, content, and the acting admin principal.

        History rows are append-only audit by design — no cleanup applies.
        """
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        updated = await _put_policy_with_retry(
            admin_client,
            entmoot_url,
            admin_workspace_id,
            _policy_fields(llm_settings_snapshot),
        )

        response = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings/history",
            headers=headers,
        )
        assert response.status_code == 200
        items = response.json()["items"]
        assert items

        # Newest-first: our write's revision is present at (or, under a
        # concurrent later write, just below) the top of the page.
        by_revision = {item["revision"]: item for item in items}
        entry = by_revision.get(updated["revision"])
        assert entry is not None, (
            f"No history entry for revision {updated['revision']}; "
            f"page revisions: {sorted(by_revision)}"
        )
        assert entry["action"] == "update"
        assert entry["changed_by"] == updated["updated_by"]
        assert entry["primary"] == llm_settings_snapshot["primary"]
        assert entry["fallbacks"] == llm_settings_snapshot["fallbacks"]
        assert entry["model_policy"] == llm_settings_snapshot["model_policy"]

    async def test_omitting_model_policy_retains_governance(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """``model_policy`` is retain-on-omit: a chain-only PUT keeps the stored
        governance rules instead of resetting them to the deny-all default.

        The bootstrap-configured policy carries a non-default rule list, so
        retention is distinguishable from a reset here.
        """
        # Retention is only observable when the stored governance differs from
        # a freshly-defaulted policy; the bootstrap-stored one does.
        assert llm_settings_snapshot["model_policy"]["rules"], (
            "Stored model_policy has no rules — retain-on-omit would be "
            "indistinguishable from a reset; bootstrap must store a real policy"
        )

        updated = await _put_policy_with_retry(
            admin_client,
            entmoot_url,
            admin_workspace_id,
            {
                "primary": llm_settings_snapshot["primary"],
                "fallbacks": llm_settings_snapshot["fallbacks"],
                # model_policy deliberately omitted (None on the wire).
                "model_policy": None,
            },
        )
        assert updated["model_policy"] == llm_settings_snapshot["model_policy"]

        stored = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        assert stored["model_policy"] == llm_settings_snapshot["model_policy"]


class TestLLMAdminWriteValidation:
    """Body validation rejects dangerous writes before anything is stored."""

    @pytest.mark.failure_mode
    async def test_clearing_the_chain_requires_confirm_clear(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """Clearing ``primary`` without ``confirm_clear`` is a 422 and nothing
        is written — the stored chain survives.

        ``confirm_clear: true`` is deliberately never sent: that would clear
        live routing for every tenant on this shared cluster.
        """
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        response = await admin_client.put(
            f"{entmoot_url}/admin/llm/settings",
            json={
                "expected_revision": llm_settings_snapshot["revision"],
                "primary": None,
                "fallbacks": [],
                "confirm_clear": False,
            },
            headers=headers,
        )

        assert response.status_code == 422
        assert "confirm_clear" in response.text

        stored = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        assert stored["primary"] is not None
        assert stored["primary"] == llm_settings_snapshot["primary"]

    @pytest.mark.failure_mode
    async def test_fallbacks_without_primary_is_rejected(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """A fallback chain with no primary is a 422 even with ``confirm_clear``
        set — validation fires before the clear path could store anything."""
        headers = {"X-Fangorn-Workspace": admin_workspace_id}
        assert llm_settings_snapshot["primary"] is not None

        response = await admin_client.put(
            f"{entmoot_url}/admin/llm/settings",
            json={
                "expected_revision": llm_settings_snapshot["revision"],
                "primary": None,
                # A real, currently-routable ref, so only the missing primary
                # can be what the validator rejects.
                "fallbacks": [llm_settings_snapshot["primary"]],
                "confirm_clear": True,
            },
            headers=headers,
        )

        assert response.status_code == 422
        assert "primary" in response.text

        stored = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        assert stored["primary"] == llm_settings_snapshot["primary"]
        assert stored["fallbacks"] == llm_settings_snapshot["fallbacks"]

    @pytest.mark.failure_mode
    async def test_a_chain_the_stored_policy_denies_is_rejected(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """A primary the STORED governance policy denies is a 422 and nothing is
        written — the stored chain stays routable under the stored policy.

        The PUT omits ``model_policy`` (retain-on-omit), so the deciding policy
        is the stored one; enforcement therefore cannot live in the request
        validator. The submitted primary is a random sentinel model id matched
        by none of the bootstrap policy's allow rules, so the deny-by-default
        action decides it. Nothing is stored either way, so this is safe on the
        shared cluster — and the governance check runs before the revision
        check, so a concurrent writer cannot turn this into a 409.
        """
        snapshot_primary = llm_settings_snapshot["primary"]
        assert snapshot_primary is not None
        assert llm_settings_snapshot["model_policy"]["default_action"] == "deny", (
            "Stored governance is not deny-by-default — a sentinel model id "
            "would be allowed and this case could not be exercised without "
            "mutating live governance"
        )
        denied_primary = {
            **snapshot_primary,
            "model_id": f"integration-test-denied-{uuid.uuid4().hex}",
        }

        response = await admin_client.put(
            f"{entmoot_url}/admin/llm/settings",
            json={
                "expected_revision": llm_settings_snapshot["revision"],
                "primary": denied_primary,
                "fallbacks": [],
            },
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )

        assert response.status_code == 422, response.text
        # The detail names the refused ref and why, not just "invalid".
        assert denied_primary["model_id"] in response.text
        assert "governance" in response.text

        stored = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        assert stored["primary"] == snapshot_primary
        assert stored["fallbacks"] == llm_settings_snapshot["fallbacks"]
        assert stored["model_policy"] == llm_settings_snapshot["model_policy"]


class TestLLMAdminDiscoveryTrigger:
    """The async trigger/status contract for model discovery.

    Asserts the 202 + poll-to-terminal protocol, never the catalog contents:
    what Bedrock returns depends on the cluster's AWS credentials (an expired
    token legitimately yields an errored snapshot). Single-region only — an
    all-regions fan-out takes minutes and rewrites the shared snapshot for
    every region. The trigger makes Entmoot call Bedrock server-side, so the
    test keeps the ``SKIP_LLM_TESTS`` gate; the ``llm`` marker is module-level.
    """

    @pytest.mark.slow
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    )
    async def test_refresh_trigger_honors_the_202_status_contract(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        """POST refresh returns 202 with a discovery status, and polling the
        status reaches a terminal state carrying a strictly newer snapshot.

        Every refresh that completes persists a snapshot with a fresh
        ``refreshed_at`` — provider errors are recorded inside it, never
        raised past it — so an unchanged timestamp means the refresh never
        ran to completion and the test times out red rather than accepting
        the previous snapshot as terminal proof."""
        headers = {"X-Fangorn-Workspace": admin_workspace_id}
        status_url = f"{entmoot_url}/admin/llm/models/refresh"

        before = await admin_client.get(status_url, headers=headers)
        assert before.status_code == 200
        before_status = before.json()
        # A cached snapshot must already exist (an admin refresh has run —
        # locally, `make dev` bootstrap does this) so terminal-state
        # assertions compare against a real prior snapshot.
        assert before_status["refreshed_at"] is not None, (
            "No cached discovery snapshot exists; trigger one refresh via "
            "POST /admin/llm/models/refresh (bootstrap normally has) before "
            "this test can assert the refresh advanced it"
        )
        before_refreshed_at = datetime.fromisoformat(before_status["refreshed_at"])

        trigger = await admin_client.post(
            status_url,
            params={"region_scope": "single-region"},
            headers=headers,
        )
        assert trigger.status_code == 202
        triggered_status = trigger.json()
        assert isinstance(triggered_status["running"], bool)
        assert isinstance(triggered_status["errors"], dict)

        deadline = time.monotonic() + _DISCOVERY_WAIT_SECONDS
        terminal: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            response = await admin_client.get(status_url, headers=headers)
            assert response.status_code == 200
            status = response.json()
            if not status["running"]:
                refreshed_at = datetime.fromisoformat(status["refreshed_at"])
                # Only a strictly newer snapshot proves OUR refresh completed;
                # the previous snapshot's recorded errors are not evidence.
                if refreshed_at > before_refreshed_at:
                    terminal = status
                    break
            await asyncio.sleep(_DISCOVERY_POLL_INTERVAL_SECONDS)

        assert terminal is not None, (
            f"Discovery persisted no new snapshot within "
            f"{_DISCOVERY_WAIT_SECONDS:.0f}s of the 202 — the triggered "
            f"refresh never completed"
        )
        assert terminal["running"] is False
        # Snapshot coherence at the terminal state (same invariant the status
        # read-path test pins): a snapshot exists in full. Provider errors are
        # legitimate terminal content (recorded, not raised), so ``errors`` is
        # deliberately unasserted.
        assert terminal["model_count"] >= 0


class TestLLMAdminWriteFailureModes:
    """Non-admin denials on the routes test_llm_admin.py does not cover."""

    @pytest.mark.failure_mode
    async def test_non_admin_gets_403_on_every_remaining_route(
        self,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        llm_settings_snapshot: dict[str, Any],
    ) -> None:
        """An analyst (workspace owner with manage, not platform admin) is 403
        on PUT settings, GET history, GET models, and GET refresh status —
        together with the GET-settings and POST-refresh denials in
        test_llm_admin.py, every admin/llm route rejects non-admins.

        The analyst sends their own workspace header, so each 403 is the
        platform-admin gate, not a workspace-membership denial. The PUT body
        is valid, carries the live revision, and differs detectably from the
        stored policy (a fallback appears), so a broken gate would surface as
        a visible write rather than hiding behind a 409 or a no-op.
        """
        analyst_headers = {"X-Fangorn-Workspace": workspace_id}
        assert llm_settings_snapshot["primary"] is not None

        put_response = await authenticated_client.put(
            f"{entmoot_url}/admin/llm/settings",
            json={
                "expected_revision": llm_settings_snapshot["revision"],
                "primary": llm_settings_snapshot["primary"],
                "fallbacks": [llm_settings_snapshot["primary"]],
                "confirm_clear": False,
            },
            headers=analyst_headers,
        )
        assert put_response.status_code == 403

        for path in (
            "/admin/llm/settings/history",
            "/admin/llm/models",
            "/admin/llm/models/refresh",
        ):
            response = await authenticated_client.get(
                f"{entmoot_url}{path}",
                headers=analyst_headers,
            )
            assert response.status_code == 403, (
                f"GET {path} as analyst: expected 403, "
                f"got {response.status_code} {response.text[:200]}"
            )

        # The gate runs before the handler: the attempted write left no trace.
        stored = await _get_settings(admin_client, entmoot_url, admin_workspace_id)
        assert stored["fallbacks"] == llm_settings_snapshot["fallbacks"]

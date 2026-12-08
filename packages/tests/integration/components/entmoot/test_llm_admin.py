"""Integration tests for the Entmoot platform LLM admin API.

Exercises the platform-admin-gated routing/policy endpoints against a real
Entmoot service:

    GET  /admin/llm/settings          — read the singleton routing policy
    PUT  /admin/llm/settings          — full-replacement update (optimistic
                                        concurrency on ``expected_revision``)
    GET  /admin/llm/settings/history  — append-only audit history
    GET  /admin/llm/models            — discovered model catalog
    GET  /admin/llm/models/refresh    — discovery status (last snapshot + running)
    POST /admin/llm/models/refresh    — trigger background discovery
    POST /admin/llm/models/test       — inline model-verification probe
                                        (non-Bedrock cases here; Bedrock
                                        outcomes in test_llm_admin_write_path.py)

The policy is not seeded at startup: environment bootstrap stores it through
this same API via ``configure-llm-policy.sh`` (the ``setup:configure-llm-policy``
step, run by ``make dev`` and the deploy pipelines), the same way dataset tests
rely on ``register-datasets.sh``. The ``configured_llm_policy`` fixture enforces
that contract: every test that reads configured-policy state depends on it, so
an unconfigured environment produces one clear setup failure naming the
bootstrap instead of scattered assertion errors.

All routes require the platform-admin role. Admin requests use ``admin_client``
together with ``admin_workspace_id`` (never the analyst ``workspace_id`` — an
admin token against the analyst's workspace produces a workspace-membership 403,
which would pass an admin gate test for entirely the wrong reason; see
``fixtures/auth.py``).

The write path is asserted non-destructively via the optimistic-concurrency 409:
we replay the currently stored policy with a deliberately stale
``expected_revision`` so shared platform state is never mutated.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_llm_admin.py -v
"""

import asyncio
import time

import httpx
import pytest
from fixtures.auth import _resolve_workspace
from fixtures.services import GATEWAY_URL

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Entmoot so an unhealthy Entmoot fails clearly (require_entmoot)
    # instead of surfacing as a confusing 503/connection-refused mid-test.
    pytest.mark.usefixtures("require_entmoot"),
]

# Bounded wait for the bootstrap-configured policy: well under the 120s
# per-test timeout, long enough to ride out a bootstrap finishing concurrently.
_POLICY_WAIT_SECONDS = 60.0
_POLICY_POLL_INTERVAL_SECONDS = 2.0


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


class TestLLMAdminSettings:
    """Read paths for the platform LLM routing policy and catalog."""

    async def test_get_settings_returns_policy(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        configured_llm_policy: None,
    ) -> None:
        """Admin GET settings returns the bootstrap-configured singleton policy."""
        response = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings",
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )

        assert response.status_code == 200
        data = response.json()
        # LLMSettings shape: primary (nullable), fallbacks (list), revision (int).
        assert "primary" in data
        assert "fallbacks" in data
        assert "revision" in data
        assert isinstance(data["fallbacks"], list)
        assert isinstance(data["revision"], int)
        assert data["revision"] >= 1
        assert isinstance(data["primary"], dict)

    async def test_get_history_returns_paginated_entries(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        configured_llm_policy: None,
    ) -> None:
        """Admin GET history returns valid audit entries newest-first."""
        settings_response = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings",
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )
        assert settings_response.status_code == 200
        settings_revision = settings_response.json()["revision"]

        response = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings/history",
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data["has_more"], bool)
        items = data["items"]
        assert items
        assert items[0]["revision"] >= max(1, settings_revision)
        assert [item["id"] for item in items] == sorted(
            (item["id"] for item in items),
            reverse=True,
        )
        for item in items:
            assert item["revision"] >= 1
            # "bootstrap" appears only in rows persisted by pre-cutover
            # deployments of the startup seed; new writes are update/clear.
            assert item["action"] in {"bootstrap", "update", "clear"}
            assert item["changed_by"]

    async def test_get_selectable_models_returns_list(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        """Admin model listing applies the selectable filter to the full cache."""
        headers = {"X-Fangorn-Workspace": admin_workspace_id}
        selectable_response = await admin_client.get(
            f"{entmoot_url}/admin/llm/models",
            params={"selectable": "true"},
            headers=headers,
        )
        all_response = await admin_client.get(
            f"{entmoot_url}/admin/llm/models",
            params={"selectable": "false"},
            headers=headers,
        )

        assert selectable_response.status_code == 200
        assert all_response.status_code == 200
        selectable_models = selectable_response.json()
        all_models = all_response.json()

        for model in selectable_models:
            assert model["selectable"] is True
            assert model["ref"]["provider"]
            assert model["ref"]["model_id"]
        for model in all_models:
            assert model["ref"]["provider"]
            assert model["ref"]["model_id"]


class TestLLMAdminDiscovery:
    """Read path for admin-triggered model discovery.

    Only the read-only status endpoint is exercised: POSTing the trigger would
    rewrite the shared catalog snapshot mid-suite (and, in a Bedrock-less
    environment, degrade every model to stale), leaking state into concurrent
    tests. The trigger's behaviour is pinned by unit tests; its non-admin 403
    is covered below without side effects because the gate runs first.
    """

    async def test_discovery_status_is_coherent(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        """The status ties the running flag to a coherent last-snapshot view."""
        response = await admin_client.get(
            f"{entmoot_url}/admin/llm/models/refresh",
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data["running"], bool)
        assert isinstance(data["errors"], dict)
        # A snapshot either exists in full or not at all — a count without a
        # timestamp (or vice versa) means the status is lying about the cache.
        if data["model_count"] is None:
            assert data["refreshed_at"] is None
            assert data["errors"] == {}
        else:
            assert data["model_count"] >= 0
            assert data["refreshed_at"] is not None


class TestLLMAdminUpdate:
    """Write path for the platform LLM routing policy."""

    async def test_stale_revision_update_returns_409(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        configured_llm_policy: None,
    ) -> None:
        """A PUT with a stale expected_revision loses the optimistic-concurrency
        check and returns 409 — without mutating shared platform state.

        We replay the currently stored policy verbatim (primary/fallbacks/
        model_policy) so the request is a semantic no-op that passes body
        validation; only the deliberately stale ``expected_revision`` triggers
        the conflict, so the assertion is the revision guard and nothing else.
        """
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        current = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings",
            headers=headers,
        )
        assert current.status_code == 200, f"Setup GET failed: {current.text}"
        settings = current.json()

        # Environment bootstrap (configure-llm-policy.sh) stores revision 1
        # before this suite runs. Revisions only increase, so a lower value can
        # never become current.
        assert settings["revision"] > 0
        stale_revision = settings["revision"] - 1
        stale_update = {
            "expected_revision": stale_revision,
            "primary": settings["primary"],
            "fallbacks": settings["fallbacks"],
            "model_policy": settings.get("model_policy"),
            # A cleared primary requires explicit confirmation.
            "confirm_clear": settings["primary"] is None,
        }

        response = await admin_client.put(
            f"{entmoot_url}/admin/llm/settings",
            json=stale_update,
            headers=headers,
        )

        assert response.status_code == 409

        # The rejected write must not have applied. llm_settings is a
        # platform-wide singleton (not workspace-isolable), so assert the
        # revision never went backwards rather than exact equality — a
        # concurrent successful write from another test/job could legitimately
        # advance it, but a rejected optimistic write never lowers it.
        after = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings",
            headers=headers,
        )
        assert after.status_code == 200
        assert after.json()["revision"] >= settings["revision"]


class TestLLMAdminFailureModes:
    """Failure mode tests for the platform LLM admin API."""

    @pytest.mark.failure_mode
    async def test_non_admin_get_settings_returns_403(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """A non-admin (analyst) is forbidden from reading platform LLM settings.

        The analyst sends their own workspace header, so a 403 here is the
        platform-admin gate — not a workspace-membership denial.
        """
        response = await authenticated_client.get(
            f"{entmoot_url}/admin/llm/settings",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_non_admin_discovery_trigger_returns_403(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """A non-admin cannot trigger discovery — and the gate runs before the
        handler, so this probe never starts a refresh on the shared catalog."""
        response = await authenticated_client.post(
            f"{entmoot_url}/admin/llm/models/refresh",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403


class TestLLMAdminModelTest:
    """Non-Bedrock cases for the inline model-verification probe.

    POST /admin/llm/models/test runs one provider round-trip inline. The two
    cases here resolve *before* any such round-trip — the platform-admin gate
    (403) and body validation (422) both run ahead of the handler — so they
    need no Bedrock credentials and mutate no shared state. The Bedrock-touching
    probe outcomes (success / provider-rejection) live in
    ``test_llm_admin_write_path.py`` under the ``llm`` marker.
    """

    @pytest.mark.failure_mode
    async def test_non_admin_model_test_returns_403(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """A non-admin cannot probe a model. The analyst sends their own
        workspace header, so a 403 is the platform-admin gate — not a
        workspace-membership denial — and because the gate runs before the
        handler, no Bedrock round-trip and no catalog mutation occurs even
        though the body is a well-formed ModelRef."""
        response = await authenticated_client.post(
            f"{entmoot_url}/admin/llm/models/test",
            json={
                "provider": "bedrock_runtime",
                "model_id": "us.anthropic.claude-sonnet-4-6",
                "region": "us-east-1",
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403

    async def test_admin_malformed_ref_returns_422(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        """An admin body that is not a valid ModelRef is rejected with 422 —
        proving the probe never ran. ``region`` and ``model_id`` are required
        (``region`` also pattern-constrained), so a body carrying only
        ``provider`` fails validation before the handler and thus before any
        provider call."""
        response = await admin_client.post(
            f"{entmoot_url}/admin/llm/models/test",
            json={"provider": "bedrock_runtime"},  # missing model_id and region
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )

        assert response.status_code == 422

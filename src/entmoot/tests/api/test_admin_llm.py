"""Tests for the platform LLM admin endpoints — routing policy + discovery.

These pin the two decisions the surface must get right without a database:

* **Every route is platform-admin gated.** The router carries
  ``require_platform_admin`` and the gate reads ``request.state.auth_context``
  (set by Warden's ``AuthMiddleware`` in production), so these tests inject the
  context via a middleware — exactly as Warden's own ``TestRequirePlatformAdmin``
  does — rather than only overriding the ``get_request_context`` dependency.
* **A revision conflict is a 409, not a 500.** An optimistic-concurrency miss
  means another admin changed the policy first; the caller must be able to
  re-read and retry.
* **Governance is enforced on write, not only in the browser.** A PUT whose
  chain the effective policy denies is a 422 and stores nothing, so the stored
  chain is always routable under the stored policy.

The settings store and model registry are simple in-memory fakes; no Postgres,
no Bedrock, no discovery.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.entmoot.api.routes.admin_llm import (
    _run_discovery_refresh,
    router,
)
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
    ModelTestResult,
    OpenAIGatewayConfig,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.warden.client import get_request_context


def _ref(model_id: str = "us.anthropic.claude-sonnet-4-6") -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id=model_id,
        region="us-east-1",
    )


def _allow_all() -> ModelGovernancePolicy:
    """A policy that allows every model — the neutral default for these fakes.

    ``ModelGovernancePolicy`` defaults to deny-all, and the PUT route now
    refuses a chain the effective policy denies, so tests that are not about
    governance seed an allow-all policy to keep asserting their own subject.
    """
    return ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)


class FakeSettingsStore:
    """In-memory ILLMSettingsStore-shaped fake for the admin routes."""

    def __init__(
        self,
        *,
        settings: LLMSettings | None = None,
        history: list[LLMSettingsHistoryEntry] | None = None,
        conflict: RevisionConflictError | None = None,
    ) -> None:
        self._settings = settings or LLMSettings(
            primary=_ref(), model_policy=_allow_all(), revision=1
        )
        self._history = history or []
        self._conflict = conflict
        self.update_calls: list[tuple[LLMSettingsUpdateRequest, str]] = []

    async def get(self) -> LLMSettings:
        return self._settings

    async def update(
        self, request: LLMSettingsUpdateRequest, *, changed_by: str
    ) -> LLMSettings:
        self.update_calls.append((request, changed_by))
        if self._conflict is not None:
            raise self._conflict
        self._settings = LLMSettings(
            primary=request.primary,
            fallbacks=request.fallbacks,
            model_policy=(
                request.model_policy
                if request.model_policy is not None
                else self._settings.model_policy
            ),
            # Retain on omit, clear on explicit null, mirroring the real store.
            openai_gateway=(
                request.openai_gateway
                if "openai_gateway" in request.model_fields_set
                else self._settings.openai_gateway
            ),
            revision=request.expected_revision + 1,
            updated_by=changed_by,
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        return self._settings

    async def history(
        self, *, limit: int, offset: int
    ) -> list[LLMSettingsHistoryEntry]:
        return self._history[offset : offset + limit]


class FakeRegistry:
    """In-memory ModelRegistry-shaped fake exposing definitions()."""

    def __init__(self, models: list[DiscoveredModel]) -> None:
        self._models = models

    async def definitions(
        self, *, refresh_if_stale: bool = True
    ) -> list[DiscoveredModel]:
        return self._models


class FakeCatalogService:
    """In-memory IModelCatalogService-shaped fake for the admin routes.

    Exposes ``get_cached_catalog`` (the listing routes) and ``test_model`` (the
    probe route). ``test_model`` returns the pre-seeded ``test_result`` and
    records the ref it was called with, so a test can assert the parsed body
    reached the service.
    """

    def __init__(
        self, catalog=None, test_result: ModelTestResult | None = None
    ) -> None:
        self._catalog = catalog
        self._test_result = test_result
        self.test_calls: list[ModelRef] = []

    async def get_cached_catalog(self):
        return self._catalog

    async def test_model(self, ref: ModelRef) -> ModelTestResult:
        self.test_calls.append(ref)
        assert self._test_result is not None, "test_result not seeded on the fake"
        return self._test_result


def _discovered(model_id: str = "us.anthropic.claude-sonnet-4-6") -> DiscoveredModel:
    return DiscoveredModel(
        ref=_ref(model_id),
        display_name="Claude Sonnet 4.6",
        provider_name="Anthropic",
        source_type="inference_profile",
        capabilities=ModelCapabilities(
            chat=True, seads=True, streaming=True, tool_use=True
        ),
        availability=ModelAvailability.AVAILABLE,
        selectable=True,
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _admin_context() -> RequestContext:
    return RequestContext(
        principal_id="admin-1",
        principal_type="user",
        workspace_id="ws-1",
        auth_token="tok",
        platform_role=PlatformRole.ADMIN,
    )


def _non_admin_context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id="ws-1",
        auth_token="tok",
        platform_role=PlatformRole.NONE,
    )


def _make_client(
    context: RequestContext,
    *,
    settings_store: FakeSettingsStore | None = None,
    registry: FakeRegistry | None = None,
    catalog_service: FakeCatalogService | None = None,
) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.llm_settings_store = settings_store or FakeSettingsStore()
    app.state.model_registry = registry or FakeRegistry([_discovered()])
    app.state.model_catalog_service = catalog_service or FakeCatalogService()

    # The platform-admin gate reads request.state.auth_context (set by Warden's
    # AuthMiddleware in production), so inject it here via middleware.
    @app.middleware("http")
    async def inject_context(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    # Handlers also take RequestContextDep (get_request_context), which reads the
    # same state; override it too so the principal id used for changed_by is set.
    app.dependency_overrides[get_request_context] = lambda: context
    return TestClient(app)


class TestGetSettings:
    def test_admin_get_settings_returns_200(self):
        client = _make_client(_admin_context())
        r = client.get("/api/v1/admin/llm/settings")
        assert r.status_code == 200, r.text
        assert r.json()["revision"] == 1

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/api/v1/admin/llm/settings"),
            ("put", "/api/v1/admin/llm/settings"),
            ("get", "/api/v1/admin/llm/settings/history"),
            ("get", "/api/v1/admin/llm/models"),
            ("post", "/api/v1/admin/llm/models/test"),
            ("post", "/api/v1/admin/llm/models/refresh"),
            ("get", "/api/v1/admin/llm/models/refresh"),
        ],
    )
    def test_non_admin_is_denied_on_every_route(self, method: str, path: str):
        # The gate is a single router-level dependency; pinning every route keeps
        # a future per-route or split-router refactor from silently widening it.
        client = _make_client(_non_admin_context())
        # An invalid PUT body must still 403, not 422 — authorization is checked
        # before body validation.
        body = {"expected_revision": 0} if method == "put" else None
        r = client.request(method, path, json=body)
        assert r.status_code == 403
        assert "Platform administrator" in r.json()["detail"]


class TestUpdateSettings:
    def test_update_success_returns_updated_policy(self):
        store = FakeSettingsStore(
            settings=LLMSettings(primary=_ref(), model_policy=_allow_all(), revision=1)
        )
        client = _make_client(_admin_context(), settings_store=store)
        body = {
            "expected_revision": 1,
            "primary": _ref("us.anthropic.claude-opus-4-5").model_dump(mode="json"),
            "fallbacks": [],
        }
        r = client.put("/api/v1/admin/llm/settings", json=body)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["revision"] == 2
        assert data["primary"]["model_id"] == "us.anthropic.claude-opus-4-5"
        assert data["updated_by"] == "admin-1"
        # The principal id from the request context is credited as changed_by.
        assert store.update_calls[0][1] == "admin-1"

    def test_revision_conflict_returns_409(self):
        store = FakeSettingsStore(conflict=RevisionConflictError(expected=1, actual=3))
        client = _make_client(_admin_context(), settings_store=store)
        body = {
            "expected_revision": 1,
            "primary": _ref().model_dump(mode="json"),
            "fallbacks": [],
        }
        with patch("fangorn.entmoot.api.routes.admin_llm.logger") as mock_logger:
            r = client.put("/api/v1/admin/llm/settings", json=body)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["current_revision"] == 3
        mock_logger.warning.assert_called_once()
        assert mock_logger.warning.call_args.kwargs["expected_revision"] == 1
        assert mock_logger.warning.call_args.kwargs["actual_revision"] == 3

    def test_clear_requires_explicit_confirmation(self):
        client = _make_client(_admin_context())

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={"expected_revision": 1, "primary": None, "fallbacks": []},
        )

        assert r.status_code == 422
        assert "confirm_clear" in r.text


class TestUpdateTriggersDiscoveryOnGatewayChange:
    """A gateway change triggers the same background refresh as
    ``POST /admin/llm/models/refresh``, closing the staleness window where an
    admin-set gateway wouldn't take effect until the next catalog refresh.
    """

    @staticmethod
    def _store(gateway: OpenAIGatewayConfig | None) -> FakeSettingsStore:
        return FakeSettingsStore(
            settings=LLMSettings(
                primary=_ref(),
                model_policy=_allow_all(),
                openai_gateway=gateway,
                revision=1,
            )
        )

    def test_setting_a_gateway_triggers_a_refresh(self):
        store = self._store(gateway=None)
        service = _BlockedCatalogService()
        client = _make_client(
            _admin_context(), settings_store=store, catalog_service=service
        )

        with client:
            r = client.put(
                "/api/v1/admin/llm/settings",
                json={
                    "expected_revision": 1,
                    "primary": _ref().model_dump(mode="json"),
                    "fallbacks": [],
                    "openai_gateway": {"base_url": "https://litellm.internal/v1"},
                },
            )

        assert r.status_code == 200, r.text
        assert service.refresh_calls == 1

    def test_changing_the_gateway_url_triggers_a_refresh(self):
        store = self._store(
            gateway=OpenAIGatewayConfig(base_url="https://old.internal/v1")
        )
        service = _BlockedCatalogService()
        client = _make_client(
            _admin_context(), settings_store=store, catalog_service=service
        )

        with client:
            r = client.put(
                "/api/v1/admin/llm/settings",
                json={
                    "expected_revision": 1,
                    "primary": _ref().model_dump(mode="json"),
                    "fallbacks": [],
                    "openai_gateway": {"base_url": "https://new.internal/v1"},
                },
            )

        assert r.status_code == 200, r.text
        assert service.refresh_calls == 1

    def test_an_unrelated_change_does_not_trigger_a_refresh(self):
        # Chain-only update; openai_gateway omitted -> retained unchanged.
        store = self._store(
            gateway=OpenAIGatewayConfig(base_url="https://litellm.internal/v1")
        )
        service = _BlockedCatalogService()
        client = _make_client(
            _admin_context(), settings_store=store, catalog_service=service
        )

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref("us.anthropic.claude-opus-4-5").model_dump(mode="json"),
                "fallbacks": [],
            },
        )

        assert r.status_code == 200, r.text
        assert service.refresh_calls == 0

    def test_submitting_the_same_gateway_does_not_trigger_a_refresh(self):
        gateway = OpenAIGatewayConfig(base_url="https://litellm.internal/v1")
        store = self._store(gateway=gateway)
        service = _BlockedCatalogService()
        client = _make_client(
            _admin_context(), settings_store=store, catalog_service=service
        )

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref().model_dump(mode="json"),
                "fallbacks": [],
                "openai_gateway": gateway.model_dump(mode="json"),
            },
        )

        assert r.status_code == 200, r.text
        assert service.refresh_calls == 0

    def test_clearing_the_gateway_triggers_a_refresh(self):
        store = self._store(
            gateway=OpenAIGatewayConfig(base_url="https://litellm.internal/v1")
        )
        service = _BlockedCatalogService()
        client = _make_client(
            _admin_context(), settings_store=store, catalog_service=service
        )

        with client:
            r = client.put(
                "/api/v1/admin/llm/settings",
                json={
                    "expected_revision": 1,
                    "primary": None,
                    "fallbacks": [],
                    "confirm_clear": True,
                    "openai_gateway": None,
                },
            )

        assert r.status_code == 200, r.text
        assert r.json()["openai_gateway"] is None
        assert service.refresh_calls == 1

    def test_a_concurrent_refresh_is_joined_not_duplicated(self):
        # A refresh already in flight is joined, not restarted.
        store = self._store(gateway=None)
        service = _BlockedCatalogService()
        client = _make_client(
            _admin_context(), settings_store=store, catalog_service=service
        )

        with client:
            client.post("/api/v1/admin/llm/models/refresh")
            r = client.put(
                "/api/v1/admin/llm/settings",
                json={
                    "expected_revision": 1,
                    "primary": _ref().model_dump(mode="json"),
                    "fallbacks": [],
                    "openai_gateway": {"base_url": "https://litellm.internal/v1"},
                },
            )

        assert r.status_code == 200, r.text
        assert service.refresh_calls == 1

    def test_a_refresh_trigger_failure_does_not_fail_the_update(self):
        # Starting the refresh task must not fail the PUT or undo the write.
        store = self._store(gateway=None)
        client = _make_client(
            _admin_context(),
            settings_store=store,
            catalog_service=FakeCatalogService(),
        )

        def _reject_task_creation(coro, **_kwargs):
            coro.close()  # avoid a "coroutine was never awaited" warning
            raise RuntimeError("no running event loop")

        with (
            patch(
                "fangorn.entmoot.api.routes.admin_llm.asyncio.create_task",
                side_effect=_reject_task_creation,
            ),
            patch("fangorn.entmoot.api.routes.admin_llm.logger") as mock_logger,
        ):
            r = client.put(
                "/api/v1/admin/llm/settings",
                json={
                    "expected_revision": 1,
                    "primary": _ref().model_dump(mode="json"),
                    "fallbacks": [],
                    "openai_gateway": {"base_url": "https://litellm.internal/v1"},
                },
            )

        assert r.status_code == 200, r.text
        assert r.json()["openai_gateway"]["base_url"] == "https://litellm.internal/v1"
        mock_logger.exception.assert_called_once_with(
            "Failed to trigger discovery refresh after gateway change"
        )


class TestUpdateGovernanceEnforcement:
    """The PUT maps the service's governance refusal to a 422 that names the cause.

    The governance verdict the listing reports is enforced on write, not only in
    the browser: without this, a scripted PUT or a stale tab stores a chain that
    ``filter_allowed_refs`` empties at submission, surfacing as a 503 at
    execution time instead of a rejected write.

    The *effective* policy is the request's ``model_policy`` when it carries one
    and the stored policy otherwise, because that field is retain-on-omit.
    """

    @staticmethod
    def _store(
        policy: ModelGovernancePolicy,
        *,
        primary: ModelRef | None = None,
    ) -> FakeSettingsStore:
        return FakeSettingsStore(
            settings=LLMSettings(
                primary=primary or _ref(),
                model_policy=policy,
                revision=1,
            )
        )

    @staticmethod
    def _deny(pattern: str) -> ModelGovernancePolicy:
        return ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern=pattern, action=ModelPolicyAction.DENY
                )
            ],
        )

    def test_denied_primary_is_422_naming_the_ref_and_the_rule(self):
        store = self._store(self._deny("us.meta.*"))
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref("us.meta.llama-3").model_dump(mode="json"),
                "fallbacks": [],
            },
        )

        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        # The ref is named in full (provider/model id/region) and so is the
        # deciding rule, so the operator can find the contract to change.
        assert "us.meta.llama-3" in detail
        assert "bedrock_runtime" in detail
        assert "us-east-1" in detail
        # The rule reads as an operator would write it, not as its positional
        # selector identity (`us.meta.*||||`).
        assert "denied by rule us.meta.*" in detail
        assert "||||" not in detail
        # Nothing was written.
        assert store.update_calls == []

    def test_a_denied_fallback_is_422_too(self):
        store = self._store(self._deny("us.meta.*"))
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref().model_dump(mode="json"),
                "fallbacks": [_ref("us.meta.llama-3").model_dump(mode="json")],
            },
        )

        assert r.status_code == 422, r.text
        assert "us.meta.llama-3" in r.json()["detail"]
        assert store.update_calls == []

    def test_policy_default_denial_names_the_default(self):
        # A deny-by-default policy with no rules: the chain is refused, but no
        # rule decided it, so the detail says so rather than naming nothing.
        store = self._store(
            ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
        )
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref().model_dump(mode="json"),
                "fallbacks": [],
            },
        )

        assert r.status_code == 422, r.text
        assert "policy default" in r.json()["detail"]
        assert store.update_calls == []

    def test_omitted_policy_is_judged_by_the_stored_one(self):
        # model_policy is retain-on-omit, so a chain-only PUT is governed by
        # what is already stored — the request carries no policy to consult.
        store = self._store(self._deny("us.meta.*"))
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref("us.meta.llama-3").model_dump(mode="json"),
                "fallbacks": [],
            },
        )

        assert r.status_code == 422, r.text
        assert store.update_calls == []

    def test_omitted_policy_allowing_the_chain_succeeds(self):
        # The same shape, allowed by the stored policy: the write goes through.
        store = self._store(self._deny("us.meta.*"))
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref("us.anthropic.claude-opus-4-5").model_dump(mode="json"),
                "fallbacks": [],
            },
        )

        assert r.status_code == 200, r.text
        assert r.json()["primary"]["model_id"] == "us.anthropic.claude-opus-4-5"
        assert len(store.update_calls) == 1

    def test_a_submitted_policy_that_allows_the_primary_wins(self):
        # The bootstrap shape (configure-llm-policy.sh): one PUT carries the
        # primary AND the policy that allows it. Judging that against the stored
        # (still deny-all) policy would make the platform unbootstrappable.
        store = self._store(
            ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
        )
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref().model_dump(mode="json"),
                "fallbacks": [],
                "model_policy": {
                    "default_action": "deny",
                    "rules": [
                        {
                            "model_id_pattern": _ref().model_id,
                            "action": "allow",
                        }
                    ],
                },
            },
        )

        assert r.status_code == 200, r.text
        assert len(store.update_calls) == 1

    def test_clearing_the_chain_is_unaffected_by_governance(self):
        # An empty chain has nothing to govern: a deny-all policy must not block
        # a confirmed clear, which is the only way out of a bad chain.
        store = self._store(
            ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
        )
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": None,
                "fallbacks": [],
                "confirm_clear": True,
            },
        )

        assert r.status_code == 200, r.text
        assert r.json()["primary"] is None
        assert len(store.update_calls) == 1

    def test_governance_is_checked_before_the_revision_is_consulted(self):
        # The service refuses before it calls the store, so the 422 cannot be
        # masked by the generic 500 handler or by the store's 409 verdict.
        store = FakeSettingsStore(
            settings=LLMSettings(
                primary=_ref(),
                model_policy=ModelGovernancePolicy(
                    default_action=ModelPolicyAction.DENY
                ),
                revision=1,
            ),
            conflict=RevisionConflictError(expected=1, actual=3),
        )
        client = _make_client(_admin_context(), settings_store=store)

        r = client.put(
            "/api/v1/admin/llm/settings",
            json={
                "expected_revision": 1,
                "primary": _ref().model_dump(mode="json"),
                "fallbacks": [],
            },
        )

        assert r.status_code == 422, r.text
        assert store.update_calls == []


class TestHistory:
    def test_history_returns_paginated_entries(self):
        entries = [
            LLMSettingsHistoryEntry(
                id=i,
                revision=i,
                primary=_ref(),
                action="update",
                changed_at=datetime(2026, 1, 1, tzinfo=UTC),
                changed_by="admin-1",
            )
            for i in range(3, 0, -1)
        ]
        store = FakeSettingsStore(history=entries)
        client = _make_client(_admin_context(), settings_store=store)
        r = client.get("/api/v1/admin/llm/settings/history", params={"limit": 2})
        assert r.status_code == 200, r.text
        data = r.json()
        assert [item["id"] for item in data["items"]] == [3, 2]
        assert data["has_more"] is True
        assert data["next_cursor"] is not None

        second = client.get(
            "/api/v1/admin/llm/settings/history",
            params={"limit": 2, "cursor": data["next_cursor"]},
        )
        assert second.status_code == 200, second.text
        page_two = second.json()
        assert [item["id"] for item in page_two["items"]] == [1]
        assert page_two["has_more"] is False
        assert page_two["next_cursor"] is None


class TestModels:
    def test_list_selectable_models_filters_the_cache(self):
        # selectable=true (default) filters the cached snapshot rather than
        # triggering a discovery refresh — the endpoint never blocks on Bedrock.
        unselectable = _discovered("us.anthropic.claude-legacy").model_copy(
            update={"selectable": False}
        )
        catalog = ModelCatalog(
            models=[_discovered(), unselectable],
            refreshed_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        client = _make_client(
            _admin_context(), catalog_service=FakeCatalogService(catalog=catalog)
        )
        r = client.get("/api/v1/admin/llm/models")
        assert r.status_code == 200, r.text
        models = r.json()
        assert [m["ref"]["model_id"] for m in models] == [
            "us.anthropic.claude-sonnet-4-6"
        ]
        assert models[0]["selectable"] is True

    def test_list_selectable_models_empty_when_cache_absent(self):
        # A cold catalog returns [] instead of hanging on a full discovery.
        client = _make_client(
            _admin_context(), catalog_service=FakeCatalogService(catalog=None)
        )
        r = client.get("/api/v1/admin/llm/models")
        assert r.status_code == 200, r.text
        assert r.json() == []

    def test_list_all_models_from_cache_when_not_selectable(self):
        catalog = ModelCatalog(
            models=[_discovered(), _discovered("us.anthropic.claude-x")],
            refreshed_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        client = _make_client(
            _admin_context(), catalog_service=FakeCatalogService(catalog=catalog)
        )
        r = client.get("/api/v1/admin/llm/models", params={"selectable": "false"})
        assert r.status_code == 200, r.text
        assert {m["ref"]["model_id"] for m in r.json()} == {
            "us.anthropic.claude-sonnet-4-6",
            "us.anthropic.claude-x",
        }

    def test_list_models_empty_when_cache_absent(self):
        client = _make_client(
            _admin_context(), catalog_service=FakeCatalogService(catalog=None)
        )
        r = client.get("/api/v1/admin/llm/models", params={"selectable": "false"})
        assert r.status_code == 200, r.text
        assert r.json() == []


class TestModelGovernanceAnnotation:
    """Every listed model carries the stored policy's verdict on it.

    ``selectable`` answers whether the platform CAN invoke a route;
    governance answers whether it MAY. The listing has to report both, or an
    operator is offered a model that ``filter_allowed_refs`` drops at
    submission.
    """

    @staticmethod
    def _catalog(*model_ids: str) -> ModelCatalog:
        return ModelCatalog(
            models=[_discovered(model_id) for model_id in model_ids],
            refreshed_at=datetime(2026, 1, 1, tzinfo=UTC),
        )

    @staticmethod
    def _store(policy: ModelGovernancePolicy) -> FakeSettingsStore:
        return FakeSettingsStore(
            settings=LLMSettings(primary=_ref(), model_policy=policy, revision=1)
        )

    def test_matching_rule_denies_and_names_its_selector(self):
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="us.meta.*", action=ModelPolicyAction.DENY
                )
            ],
        )
        client = _make_client(
            _admin_context(),
            settings_store=self._store(policy),
            catalog_service=FakeCatalogService(
                catalog=self._catalog(
                    "us.anthropic.claude-sonnet-4-6", "us.meta.llama-3"
                )
            ),
        )

        r = client.get("/api/v1/admin/llm/models")

        assert r.status_code == 200, r.text
        verdicts = {
            m["ref"]["model_id"]: (m["policy_action"], m["policy_match"])
            for m in r.json()
        }
        assert verdicts["us.anthropic.claude-sonnet-4-6"] == ("allow", None)
        # The selector names the rule so the UI can say which contract applied.
        assert verdicts["us.meta.llama-3"] == ("deny", "us.meta.*||||")

    def test_default_action_decides_with_no_selector_to_name(self):
        # A deny-by-default policy with no rules: the model is denied, but no
        # rule decided it, so there is nothing to name.
        client = _make_client(
            _admin_context(),
            settings_store=self._store(
                ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
            ),
            catalog_service=FakeCatalogService(
                catalog=self._catalog("us.anthropic.claude-sonnet-4-6")
            ),
        )

        r = client.get("/api/v1/admin/llm/models")

        assert r.status_code == 200, r.text
        assert r.json()[0]["policy_action"] == "deny"
        assert r.json()[0]["policy_match"] is None

    def test_a_denied_model_stays_selectable(self):
        # Governance must not be folded into selectable: route resolution and
        # catalog dedup both order on it, so a deny would change which route
        # a bare model id resolves to.
        client = _make_client(
            _admin_context(),
            settings_store=self._store(
                ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
            ),
            catalog_service=FakeCatalogService(
                catalog=self._catalog("us.anthropic.claude-sonnet-4-6")
            ),
        )

        r = client.get("/api/v1/admin/llm/models")

        assert r.json()[0]["selectable"] is True
        assert r.json()[0]["policy_action"] == "deny"

    def test_the_full_snapshot_is_annotated_too(self):
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="*legacy*", action=ModelPolicyAction.DENY
                )
            ],
        )
        unselectable = _discovered("us.anthropic.claude-legacy").model_copy(
            update={"selectable": False}
        )
        catalog = ModelCatalog(
            models=[_discovered(), unselectable],
            refreshed_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        client = _make_client(
            _admin_context(),
            settings_store=self._store(policy),
            catalog_service=FakeCatalogService(catalog=catalog),
        )

        r = client.get("/api/v1/admin/llm/models", params={"selectable": "false"})

        verdicts = {m["ref"]["model_id"]: m["policy_action"] for m in r.json()}
        assert verdicts == {
            "us.anthropic.claude-sonnet-4-6": "allow",
            "us.anthropic.claude-legacy": "deny",
        }


class TestModelTest:
    """The inline model-verification probe (POST /admin/llm/models/test)."""

    def _probe(self, service: FakeCatalogService, body: dict):
        client = _make_client(_admin_context(), catalog_service=service)
        return client.post("/api/v1/admin/llm/models/test", json=body)

    def test_passing_probe_returns_the_success_verdict(self):
        # The route returns the service's verdict verbatim and probes exactly
        # the ref parsed from the body.
        ref = _ref()
        service = FakeCatalogService(
            test_result=ModelTestResult(ref=ref, success=True, latency_ms=42)
        )
        r = self._probe(service, ref.model_dump(mode="json"))
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["success"] is True
        assert data["tool_use_unsupported"] is False
        assert data["ref"]["model_id"] == ref.model_id
        assert service.test_calls == [ref]

    @pytest.mark.parametrize("is_persisted", [True, False])
    def test_passing_probe_reports_whether_the_mark_was_persisted(
        self, is_persisted: bool
    ):
        # A pass whose mark was deferred (a refresh held the catalog lock past
        # the bound) leaves the model unselectable, and no refresh restores it:
        # the caller must see the deferral on the response to know to re-probe.
        ref = _ref()
        service = FakeCatalogService(
            test_result=ModelTestResult(
                ref=ref,
                success=True,
                latency_ms=42,
                verification_persisted=is_persisted,
            )
        )
        r = self._probe(service, ref.model_dump(mode="json"))
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["success"] is True
        assert data["verification_persisted"] is is_persisted

    def test_tool_use_rejection_is_a_200_with_the_flag_set(self):
        # A refused tool-use contract is a normal outcome (200, success=false),
        # never an error — and it is flagged distinctly from a plain failure.
        ref = _ref()
        service = FakeCatalogService(
            test_result=ModelTestResult(
                ref=ref,
                success=False,
                latency_ms=15,
                error="model does not support tool use",
                tool_use_unsupported=True,
            )
        )
        r = self._probe(service, ref.model_dump(mode="json"))
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["success"] is False
        assert data["tool_use_unsupported"] is True

    def test_malformed_ref_is_422_and_never_probes(self):
        # Body validation rejects a non-ModelRef before the handler runs, so no
        # provider round-trip is attempted.
        service = FakeCatalogService(
            test_result=ModelTestResult(ref=_ref(), success=True, latency_ms=1)
        )
        r = self._probe(service, {"provider": "bedrock_runtime"})  # no model_id/region
        assert r.status_code == 422
        assert service.test_calls == []

    def test_probe_performs_no_policy_write(self):
        # A probe verifies a model; it must never touch the routing policy. This
        # is the deterministic counterpart to the integration suite, which can
        # only observe the platform-wide llm_settings revision (moved by other
        # writers) rather than assert this endpoint left it alone.
        ref = _ref()
        settings_store = FakeSettingsStore()
        service = FakeCatalogService(
            test_result=ModelTestResult(ref=ref, success=True, latency_ms=42)
        )
        client = _make_client(
            _admin_context(), settings_store=settings_store, catalog_service=service
        )
        r = client.post(
            "/api/v1/admin/llm/models/test", json=ref.model_dump(mode="json")
        )
        assert r.status_code == 200, r.text
        assert settings_store.update_calls == []

    def test_internal_fault_is_a_scrubbed_500(self):
        # A probe that raises internally must surface a fixed detail, never
        # str(error) — the raw message can carry credentials or connection
        # strings. (A provider *rejection* is a 200; only a raise is a 500.)
        client = _make_client(
            _admin_context(), catalog_service=_ExplodingCatalogService()
        )
        r = client.post(
            "/api/v1/admin/llm/models/test", json=_ref().model_dump(mode="json")
        )
        assert r.status_code == 500
        assert "hunter2" not in r.text
        assert r.json()["detail"] == "Failed to test model"


class _BlockedCatalogService(FakeCatalogService):
    """Catalog service whose refresh starts and then blocks until cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.refresh_calls = 0
        self.refresh_scopes: list[str | None] = []

    async def refresh(self, *, region_scope: str | None = None):
        self.refresh_calls += 1
        self.refresh_scopes.append(region_scope)
        await asyncio.Event().wait()


class TestModelDiscovery:
    def test_trigger_returns_202_and_coalesces_concurrent_triggers(self):
        service = _BlockedCatalogService()
        client = _make_client(_admin_context(), catalog_service=service)
        with client:
            first = client.post("/api/v1/admin/llm/models/refresh")
            second = client.post("/api/v1/admin/llm/models/refresh")

        assert first.status_code == 202, first.text
        assert first.json()["running"] is True
        assert second.status_code == 202, second.text
        assert second.json()["running"] is True
        # The second trigger joins the in-flight refresh instead of stacking one.
        assert service.refresh_calls == 1

    def test_trigger_passes_region_scope_override_through(self):
        service = _BlockedCatalogService()
        client = _make_client(_admin_context(), catalog_service=service)
        with client:
            r = client.post(
                "/api/v1/admin/llm/models/refresh",
                params={"region_scope": "all-regions"},
            )

        assert r.status_code == 202, r.text
        assert service.refresh_scopes == ["all-regions"]

    def test_trigger_rejects_an_unknown_region_scope(self):
        client = _make_client(
            _admin_context(), catalog_service=_BlockedCatalogService()
        )
        r = client.post(
            "/api/v1/admin/llm/models/refresh",
            params={"region_scope": "some-regions"},
        )
        assert r.status_code == 422

    def test_status_reports_last_snapshot_and_provider_errors(self):
        errors = {"bedrock_runtime:eu-west-1": "ClientError: AccessDeniedException"}
        catalog = ModelCatalog(
            models=[_discovered()],
            refreshed_at=datetime(2026, 1, 1, tzinfo=UTC),
            errors=errors,
        )
        client = _make_client(
            _admin_context(), catalog_service=FakeCatalogService(catalog=catalog)
        )
        r = client.get("/api/v1/admin/llm/models/refresh")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["running"] is False
        assert data["model_count"] == 1
        # The per-provider/region detail reaches the operator, not just a count.
        assert data["errors"] == errors

    def test_status_before_any_discovery_reports_empty(self):
        client = _make_client(
            _admin_context(), catalog_service=FakeCatalogService(catalog=None)
        )
        r = client.get("/api/v1/admin/llm/models/refresh")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["running"] is False
        assert data["model_count"] is None
        assert data["errors"] == {}


class TestDiscoveryRefreshRunner:
    """The background half of the trigger: logging and failure containment."""

    @pytest.mark.asyncio
    async def test_success_logs_counts_and_warns_on_provider_errors(self):
        errors = {"bedrock_runtime:eu-west-1": "ClientError: AccessDeniedException"}
        service = FakeCatalogService()
        service.refresh = AsyncMock(
            return_value=SimpleNamespace(models=[object()], errors=errors)
        )
        with patch("fangorn.entmoot.api.routes.admin_llm.logger") as mock_logger:
            await _run_discovery_refresh(service)

        mock_logger.info.assert_called_once_with(
            "Model catalog discovery completed",
            model_count=1,
            error_count=1,
        )
        mock_logger.warning.assert_called_once_with(
            "Model catalog discovery reported provider errors",
            errors=errors,
        )

    @pytest.mark.asyncio
    async def test_clean_run_emits_no_warning(self):
        service = FakeCatalogService()
        service.refresh = AsyncMock(
            return_value=SimpleNamespace(models=[object()], errors={})
        )
        with patch("fangorn.entmoot.api.routes.admin_llm.logger") as mock_logger:
            await _run_discovery_refresh(service)

        mock_logger.warning.assert_not_called()

    @pytest.mark.asyncio
    async def test_refresh_failure_is_logged_not_raised(self):
        service = FakeCatalogService()
        service.refresh = AsyncMock(side_effect=RuntimeError("discovery failed"))
        with patch("fangorn.entmoot.api.routes.admin_llm.logger") as mock_logger:
            await _run_discovery_refresh(service)

        mock_logger.exception.assert_called_once_with("Model catalog discovery failed")

    @pytest.mark.asyncio
    async def test_cancellation_propagates(self):
        service = FakeCatalogService()
        service.refresh = AsyncMock(side_effect=asyncio.CancelledError)
        with pytest.raises(asyncio.CancelledError):
            await _run_discovery_refresh(service)


_SENSITIVE_ERROR = "connection refused host=db user=entmoot password=hunter2"


class _ExplodingSettingsStore(FakeSettingsStore):
    """Store whose every method fails with a detail that must never leak."""

    async def get(self) -> LLMSettings:
        raise RuntimeError(_SENSITIVE_ERROR)

    async def update(
        self, request: LLMSettingsUpdateRequest, *, changed_by: str
    ) -> LLMSettings:
        raise RuntimeError(_SENSITIVE_ERROR)

    async def history(
        self, *, limit: int, offset: int
    ) -> list[LLMSettingsHistoryEntry]:
        raise RuntimeError(_SENSITIVE_ERROR)


class _ExplodingCatalogService:
    async def get_cached_catalog(self):
        raise RuntimeError(_SENSITIVE_ERROR)

    async def test_model(self, ref):
        raise RuntimeError(_SENSITIVE_ERROR)


class TestErrorScrubbing:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/api/v1/admin/llm/settings"),
            ("put", "/api/v1/admin/llm/settings"),
            ("get", "/api/v1/admin/llm/settings/history"),
            ("get", "/api/v1/admin/llm/models"),
            ("get", "/api/v1/admin/llm/models/refresh"),
        ],
    )
    def test_dependency_failure_is_a_scrubbed_500(self, method: str, path: str):
        # An asyncpg/provider error must surface as a fixed detail, never as
        # str(error) — the raw message can carry connection strings or rows.
        client = _make_client(
            _admin_context(),
            settings_store=_ExplodingSettingsStore(),
            catalog_service=_ExplodingCatalogService(),
        )
        body = (
            {
                "expected_revision": 1,
                "primary": _ref().model_dump(mode="json"),
                "fallbacks": [],
            }
            if method == "put"
            else None
        )
        r = client.request(method, path, json=body)
        assert r.status_code == 500
        assert "hunter2" not in r.text
        assert "Failed to" in r.json()["detail"]

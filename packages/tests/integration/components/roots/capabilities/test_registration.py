"""Component tests for roots-mlops-capabilities — the registration surface.

These exercise the static tools (``RegisterCapability``,
``DeleteCapability``) and the dynamic tool materialization. Registration
smoke-tests the endpoint, so the module deploys one trivial compute endpoint per
registering workspace and shares it across the tests.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/capabilities/ -v
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from build_helpers_capability import deploy_compute_endpoint
from conftest import (
    MCP_TIMEOUT_STANDARD,
    cleanup_error,
    create_mcp_session,
    get_mcp_text,
    xylem_gateway_mcp_url,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component, pytest.mark.timeout(600)]

_PREDICTOR_CODE = 'def predict(payload):\n    return {"predictions": [0.0]}\n'
_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "x": {"type": "number", "description": "First numeric feature."},
        "y": {"type": "number", "description": "Second numeric feature."},
    },
    "required": ["x", "y"],
}
_OUTPUT_SCHEMA = {"type": "object", "properties": {"predictions": {"type": "array"}}}
_ANALYST = "analyst"
_WS1 = "test-user-ws1"


def _unique_name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _search_tools_hit(result_text: str, qualified_name: str) -> bool:
    """True if ``qualified_name`` is an actual SearchTools hit.

    The SearchTools result *header* echoes the query verbatim
    (``Found N tool(s) matching '<query>':``), so a bare substring check is a
    false positive when the query happens to contain the tool name. A genuine
    hit is rendered by the presenter as a bolded ``- **server_id_ToolName**``
    entry — match that.
    """
    return f"**{qualified_name}**" in result_text


@pytest.fixture(scope="module")
async def served_endpoints(
    require_component_module, auth_provider
) -> AsyncIterator[dict[str, str]]:
    """One live endpoint per registering user, kept up by an anchor capability.

    Registration smoke-tests the endpoint, so it must serve. The anchor keeps
    each test's ``DeleteCapability`` from tearing the shared endpoint down.
    """
    from fixtures.auth import _resolve_workspace
    from fixtures.services import GATEWAY_URL

    await require_component_module(
        "roots_mlops_training", "roots_mlops_kserve", "roots_mlops_capabilities"
    )
    mcp_url = xylem_gateway_mcp_url(f"{GATEWAY_URL}/xylem/api/v1")
    endpoints: dict[str, str] = {}
    anchors: dict[str, str] = {}

    async def _headers(user: str) -> dict[str, str]:
        token = await auth_provider.get_token(user)
        async with httpx.AsyncClient(timeout=30.0) as client:
            workspace_id = await _resolve_workspace(client, token, user)
        return {"Authorization": f"Bearer {token}", "X-Fangorn-Workspace": workspace_id}

    async def _serve(user: str) -> None:
        async with create_mcp_session(mcp_url, await _headers(user)) as session:
            name = _unique_name("registration_anchor")
            endpoints[user] = await deploy_compute_endpoint(
                session,
                capability_name=name,
                code=_PREDICTOR_CODE,
                input_schema=_INPUT_SCHEMA,
                output_schema=_OUTPUT_SCHEMA,
                sample_input={"x": 1.0, "y": 2.0},
            )
            result = await session.call_tool(
                "roots-mlops-capabilities_RegisterCapability",
                {
                    **_payload_for(endpoints[user]),
                    "name": name,
                    "description": "Keeps the shared test endpoint alive.",
                    "instructions": "Test anchor; do not invoke.",
                },
            )
            assert not result.isError, f"Anchor failed: {get_mcp_text(result)}"
            anchors[user] = json.loads(get_mcp_text(result))["name"]

    async def _release(user: str, endpoint: str) -> None:
        calls = [
            ("roots-mlops-capabilities_DeleteEndpoint", {"endpoint_name": endpoint})
        ]
        if user in anchors:
            calls.insert(
                0,
                ("roots-mlops-capabilities_DeleteCapability", {"name": anchors[user]}),
            )
        try:
            async with create_mcp_session(mcp_url, await _headers(user)) as session:
                for tool, args in calls:
                    try:
                        note = cleanup_error(await session.call_tool(tool, args), tool)
                    except Exception as e:
                        note = f"{tool}: {type(e).__name__}: {e}"
                    if note:
                        errors.append(note)
        except Exception as e:
            errors.append(f"cleanup session for {user}: {type(e).__name__}: {e}")

    errors: list[str] = []
    try:
        outcomes = await asyncio.gather(
            *(_serve(user) for user in (_ANALYST, _WS1)), return_exceptions=True
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        yield endpoints
    finally:
        for user, endpoint in endpoints.items():
            await _release(user, endpoint)
        if errors:
            pytest.fail("Resource cleanup failed: " + "; ".join(errors))


def _payload_for(endpoint: str) -> dict:
    return {
        "name": _unique_name("test_predict"),
        "endpoint_name": endpoint,
        "model_name": endpoint,
        "description": "Test capability used by component tests.",
        "instructions": (
            "Test capability: pass numeric features, receive predictions. "
            "Trained on synthetic data; not for production use."
        ),
        "input_schema": _INPUT_SCHEMA,
        "output_schema": _OUTPUT_SCHEMA,
        "kind": "compute",
        "dataset_ids": [],
    }


@pytest.fixture
async def capability_payload(served_endpoints: dict[str, str]) -> dict:
    """A valid ``RegisterCapability`` payload against the analyst's endpoint."""
    return _payload_for(served_endpoints[_ANALYST])


@pytest.mark.usefixtures("require_roots_mlops_capabilities", "require_xylem")
class TestCapabilityRegistrationLifecycle:
    async def test_register_surfaces_new_tool(
        self,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
        capability_payload: dict,
    ) -> None:
        """RegisterCapability creates a new MCP tool with the registered
        name, description, and input schema."""
        mcp_url = f"{roots_capabilities_url}/mcp"
        headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        cap_name = capability_payload["name"]
        try:
            async with create_mcp_session(
                mcp_url, headers, MCP_TIMEOUT_STANDARD
            ) as session:
                # RegisterCapability is always present.
                tools = await session.list_tools()
                visible = {t.name for t in tools.tools}
                assert "RegisterCapability" in visible
                assert "DeleteCapability" in visible

                register_result = await session.call_tool(
                    name="RegisterCapability",
                    arguments=capability_payload,
                )
                assert not register_result.isError, (
                    f"RegisterCapability failed: {get_mcp_text(register_result)}"
                )
                payload = json.loads(get_mcp_text(register_result))
                assert payload["status"] == "registered"
                assert payload["name"] == cap_name
                assert payload["workspace_id"] == workspace_id
                assert payload["discoverable"] is True

                # The new tool should appear on this server's list_tools. The
                # session goes through Xylem, whose projection is current here:
                # RegisterCapability publishes synchronously (roots-mlops-capabilities
                # calls POST /gateway/servers/{id}/refresh/self before answering,
                # hence `discoverable`), and every gateway list_tools reconciles
                # against the registry.
                refreshed = await session.list_tools()
                visible_after = {t.name for t in refreshed.tools}
                assert cap_name in visible_after, (
                    f"New capability {cap_name} did not surface. "
                    f"Tools: {sorted(visible_after)}"
                )

                tool = next(t for t in refreshed.tools if t.name == cap_name)
                assert "How to use" in (tool.description or "")
                assert (tool.inputSchema or {}).get("type") == "object"
                assert "x" in (tool.inputSchema or {}).get("properties", {})
        finally:
            await _teardown(mcp_url, headers, cap_name)

    async def test_reregister_same_name_upserts_in_place(
        self,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
        capability_payload: dict,
    ) -> None:
        """Re-registering the same name updates the existing row — the
        MLflow-version flow a retrained model follows."""
        mcp_url = f"{roots_capabilities_url}/mcp"
        headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        cap_name = capability_payload["name"]
        try:
            async with create_mcp_session(
                mcp_url, headers, MCP_TIMEOUT_STANDARD
            ) as session:
                first = await session.call_tool(
                    name="RegisterCapability",
                    arguments=capability_payload,
                )
                assert not first.isError
                first_id = json.loads(get_mcp_text(first))["capability_id"]

                # Second registration — different description, same name.
                updated = dict(capability_payload)
                updated["description"] = "Updated description."
                second = await session.call_tool(
                    name="RegisterCapability",
                    arguments=updated,
                )
                assert not second.isError
                second_id = json.loads(get_mcp_text(second))["capability_id"]

                # Same row id — update in place, not a new row.
                assert first_id == second_id, (
                    "Re-registration must upsert in place; got different "
                    f"capability_ids ({first_id} vs {second_id})"
                )

                refreshed = await session.list_tools()
                tool = next(t for t in refreshed.tools if t.name == cap_name)
                assert "Updated description." in (tool.description or "")
        finally:
            await _teardown(mcp_url, headers, cap_name)

    async def test_register_rejects_invalid_name(
        self,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Bad MCP-tool names are rejected before we touch Postgres or
        the tool manager."""
        mcp_url = f"{roots_capabilities_url}/mcp"
        headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        bad = {**_payload_for("mlops-serve-unused"), "name": "has.dots.and spaces"}
        async with create_mcp_session(
            mcp_url, headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="RegisterCapability",
                arguments=bad,
            )
            assert result.isError, (
                "Invalid capability name should have been rejected at registration time"
            )
            assert "has.dots.and spaces" in get_mcp_text(result)

    async def test_delete_removes_tool(
        self,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
        capability_payload: dict,
    ) -> None:
        """DeleteCapability drops the row and unregisters the MCP tool.
        The KServe endpoint is unaffected."""
        mcp_url = f"{roots_capabilities_url}/mcp"
        headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        cap_name = capability_payload["name"]
        try:
            async with create_mcp_session(
                mcp_url, headers, MCP_TIMEOUT_STANDARD
            ) as session:
                registered = await session.call_tool(
                    name="RegisterCapability", arguments=capability_payload
                )
                assert not registered.isError

                deleted = await session.call_tool(
                    name="DeleteCapability", arguments={"name": cap_name}
                )
                assert not deleted.isError
                payload = json.loads(get_mcp_text(deleted))
                assert payload["status"] == "deleted"
                assert payload["name"] == cap_name
                assert payload["dropped_from_gateway"] is True

                # Tool is gone from list_tools.
                refreshed = await session.list_tools()
                visible = {t.name for t in refreshed.tools}
                assert cap_name not in visible
        finally:
            await _teardown(mcp_url, headers, cap_name)

    async def test_delete_unknown_capability_returns_error(
        self,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        mcp_url = f"{roots_capabilities_url}/mcp"
        headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="DeleteCapability",
                arguments={"name": _unique_name("ghost")},
            )
            assert result.isError, (
                "Deleting a non-existent capability must surface TOOL_NOT_FOUND"
            )

    async def test_a_candidate_is_versioned_but_not_served(
        self,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
        capability_payload: dict,
    ) -> None:
        """A candidate is smoke-tested against the live endpoint and recorded as a
        version, but installs no tool."""
        mcp_url = f"{roots_capabilities_url}/mcp"
        headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        cap_name = capability_payload["name"]
        try:
            async with create_mcp_session(
                mcp_url, headers, MCP_TIMEOUT_STANDARD
            ) as session:
                result = await session.call_tool(
                    name="RegisterCapability",
                    arguments={**capability_payload, "candidate": True},
                )
                assert not result.isError, get_mcp_text(result)
                candidate = json.loads(get_mcp_text(result))
                assert (candidate["status"], candidate["version"]) == ("candidate", 1)
                assert candidate["smoke_test"]["ok"] is True
                assert "skipped" not in candidate["smoke_test"]

                visible = {t.name for t in (await session.list_tools()).tools}
                assert cap_name not in visible
                versions = await session.call_tool(
                    "ListCapabilityVersions", {"name": cap_name}
                )
                assert [
                    (v["id"], v["state"], v["schema_hash"])
                    for v in json.loads(get_mcp_text(versions))
                ] == [
                    (candidate["version_id"], "candidate", candidate["schema"]["hash"])
                ]
        finally:
            await _teardown(mcp_url, headers, cap_name)


async def _teardown(mcp_url: str, headers: dict, cap_name: str) -> None:
    """Best-effort cleanup. Silent if the capability is already gone."""
    try:
        async with create_mcp_session(
            mcp_url, headers, MCP_TIMEOUT_STANDARD
        ) as session:
            await session.call_tool(
                name="DeleteCapability", arguments={"name": cap_name}
            )
    except Exception:
        pass


@pytest.mark.usefixtures("require_roots_mlops_capabilities", "require_xylem")
class TestXylemGatewayProjection:
    """The registered capability surfaces through Xylem's gateway with
    ``workspace_id`` stamped on the tool row, so ListTools on the
    gateway MCP endpoint filters correctly.
    """

    async def test_capability_appears_in_xylem_passthrough(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
        capability_payload: dict,
    ) -> None:
        caps_mcp_url = f"{roots_capabilities_url}/mcp"
        caps_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        cap_name = capability_payload["name"]
        try:
            async with create_mcp_session(
                caps_mcp_url, caps_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                registered = await session.call_tool(
                    name="RegisterCapability", arguments=capability_payload
                )
                assert not registered.isError

            # Xylem's REST search should find the new tool with the
            # expected workspace scope.
            response = await authenticated_client.get(
                f"{xylem_url}/gateway/tools/search",
                params={
                    "server_id": "roots-mlops-capabilities",
                    "limit": 100,
                },
            )
            assert response.status_code == 200
            names = {item["tool"]["name"] for item in response.json().get("items", [])}
            assert cap_name in names, (
                f"Capability {cap_name} did not surface in Xylem's "
                f"registry after registration + refresh. Got: "
                f"{sorted(n for n in names if n.startswith('test_'))}"
            )
        finally:
            await _teardown(caps_mcp_url, caps_headers, cap_name)

    async def test_capability_leaves_xylem_registry_after_delete(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_capabilities_url: str,
        workspace_id: str,
        auth_token: str,
        capability_payload: dict,
    ) -> None:
        """Delete must remove the tool from Xylem's registry, not just report it
        dropped. A regression returning ``dropped_from_gateway: true`` while
        leaving the row would let an agent discover and invoke a capability whose
        backing is gone — the state ``dropped_from_gateway_warning`` calls
        dangerous. Mirrors the register-side passthrough assertion, inverted.

        Presence is established before the delete so the absence assertion can't
        pass vacuously; the search filters by exact ``tool_names`` scoped to this
        workspace so it can't fail open under a truncated page. A concurrent
        whole-server republish can *durably* overwrite this server's projection —
        ``put_tools`` replaces it from a snapshot taken before the write, and
        nothing re-introspects on a timer — so the exposed precondition is the
        presence gate (another job's stale-snapshot register could drop this
        tool); the ``consecutive=2`` absence check is belt-and-braces, not a fix
        for that.
        """
        caps_mcp_url = f"{roots_capabilities_url}/mcp"
        caps_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        cap_name = capability_payload["name"]

        async def _registry_has_tool() -> bool:
            response = await authenticated_client.get(
                f"{xylem_url}/gateway/tools/search",
                params={
                    "server_id": "roots-mlops-capabilities",
                    "tool_names": cap_name,
                },
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 200
            names = {item["tool"]["name"] for item in response.json().get("items", [])}
            return cap_name in names

        async def _poll_until(present: bool, consecutive: int = 1) -> bool:
            hits = 0
            deadline = _PROPAGATION_TIMEOUT_S
            while deadline > 0:
                hits = hits + 1 if await _registry_has_tool() == present else 0
                if hits >= consecutive:
                    return True
                await asyncio.sleep(_PROPAGATION_POLL_S)
                deadline -= _PROPAGATION_POLL_S
            return False

        try:
            async with create_mcp_session(
                caps_mcp_url, caps_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                registered = await session.call_tool(
                    name="RegisterCapability", arguments=capability_payload
                )
                assert not registered.isError

                assert await _poll_until(present=True), (
                    f"Capability {cap_name} never reached Xylem's registry after "
                    f"register — the absence check below would be vacuous."
                )

                deleted = await session.call_tool(
                    name="DeleteCapability", arguments={"name": cap_name}
                )
                assert not deleted.isError

            assert await _poll_until(present=False, consecutive=2), (
                f"Capability {cap_name} still in Xylem's registry "
                f"{_PROPAGATION_TIMEOUT_S}s after delete — dropped_from_gateway "
                f"was reported but the row did not leave the gateway."
            )
        finally:
            await _teardown(caps_mcp_url, caps_headers, cap_name)


async def _register_capability(
    roots_capabilities_url: str,
    workspace_id: str,
    auth_token: str,
    payload: dict,
) -> None:
    """Register a capability in ``workspace_id`` (fails fast on error)."""
    headers = {
        "X-Fangorn-Workspace": workspace_id,
        "Authorization": f"Bearer {auth_token}",
    }
    async with create_mcp_session(
        f"{roots_capabilities_url}/mcp", headers, MCP_TIMEOUT_STANDARD
    ) as session:
        result = await session.call_tool(name="RegisterCapability", arguments=payload)
        assert not result.isError, (
            f"RegisterCapability setup failed: {get_mcp_text(result)}"
        )


async def _search_tools_via_gateway(
    xylem_mcp_url: str,
    workspace_id: str,
    auth_token: str,
    query: str,
    mcp_timeout: float,
) -> str:
    """Call the gateway MCP SearchTools tool as ``workspace_id`` and return text.

    This drives the MCP ``SearchTools`` handler specifically — a different code
    path from the REST ``/gateway/tools/search`` endpoint the sibling isolation
    test covers.
    """
    headers = {
        "X-Fangorn-Workspace": workspace_id,
        "Authorization": f"Bearer {auth_token}",
    }
    async with create_mcp_session(xylem_mcp_url, headers, mcp_timeout) as session:
        result = await session.call_tool(
            name="SearchTools", arguments={"query": query, "limit": 50}
        )
        assert not result.isError, f"SearchTools failed: {get_mcp_text(result)}"
        return get_mcp_text(result)


# Registration publishes the tool into the gateway registry synchronously and
# reports the outcome (`discoverable`). These polls absorb registry commit /
# visibility lag and a concurrent whole-server republish (the case the delete
# test's consecutive-miss check hardens against), not a lost publish: there is
# no periodic re-introspection of a self-publishing server, and every list read
# reconciles against the registry, so a tool that published is found once the
# write is visible.
_PROPAGATION_TIMEOUT_S = 25.0
_PROPAGATION_POLL_S = 2.0


async def _wait_until_searchable(
    xylem_mcp_url: str,
    workspace_id: str,
    auth_token: str,
    query: str,
    qualified_name: str,
    mcp_timeout: float,
) -> str:
    """Poll SearchTools until ``qualified_name`` surfaces for ``workspace_id``.

    Returns the last result text. Fails if the tool never propagates — used to
    PROVE a capability reached Xylem's registry before an isolation test asserts
    another workspace can't see it (otherwise ws2's absence would be a
    non-propagation false pass, not real isolation).
    """
    deadline = _PROPAGATION_TIMEOUT_S
    text = ""
    while deadline > 0:
        text = await _search_tools_via_gateway(
            xylem_mcp_url, workspace_id, auth_token, query, mcp_timeout
        )
        if _search_tools_hit(text, qualified_name):
            return text
        await asyncio.sleep(_PROPAGATION_POLL_S)
        deadline -= _PROPAGATION_POLL_S
    raise AssertionError(
        f"Capability {qualified_name!r} never surfaced in {workspace_id}'s "
        f"SearchTools within {_PROPAGATION_TIMEOUT_S}s — cannot assert "
        f"isolation against a capability that never propagated. "
        f"Last result:\n{text[:400]}"
    )


@pytest.mark.usefixtures("require_roots_mlops_capabilities", "require_xylem")
class TestCapabilityWorkspaceIsolationInSearch:
    """The MCP ``SearchTools`` handler must honour workspace scope.

    A capability registered in one workspace is *private* to it (its tool row
    carries a non-NULL ``workspace_id``). Discovery via ``SearchTools`` must
    show a caller only globally-visible tools (``workspace_id IS NULL``) plus
    tools scoped to their own workspace — the "public OR mine" union.

    These drive the MCP ``SearchTools`` tool directly, which is a distinct code
    path from both the ESRI-tool passthrough tests and the REST
    ``/gateway/tools/search`` endpoint the capability isolation test exercises.
    ``SearchTools`` previously forwarded no ``workspace_id`` to the registry, so
    a capability registered in workspace A leaked into every workspace's search.
    A capability is staged with ``RegisterCapability`` (no KServe endpoint
    needed — registration only writes the catalogue row).
    """

    async def test_capability_hidden_from_other_workspace_search(
        self,
        roots_capabilities_url: str,
        xylem_mcp_url: str,
        ws1_workspace_id: str,
        ws1_auth_token: str,
        ws2_workspace_id: str,
        ws2_auth_token: str,
        mcp_timeout_standard: float,
        capability_payload: dict,
        served_endpoints: dict[str, str],
    ) -> None:
        """ws1's private capability must not appear in ws2's SearchTools."""
        assert ws1_workspace_id != ws2_workspace_id, (
            "Isolation test needs two distinct workspaces"
        )
        cap_name = capability_payload["name"]
        qualified = f"roots-mlops-capabilities_{cap_name}"
        caps_headers = {
            "X-Fangorn-Workspace": ws1_workspace_id,
            "Authorization": f"Bearer {ws1_auth_token}",
        }
        try:
            await _register_capability(
                roots_capabilities_url,
                ws1_workspace_id,
                ws1_auth_token,
                {
                    **_payload_for(served_endpoints[_WS1]),
                    "name": capability_payload["name"],
                },
            )

            # PROVE the capability actually reached Xylem's registry by confirming
            # its OWNER (ws1) can find it. Without this, ws2's absence below could
            # be mere non-propagation (a false pass), not real isolation.
            await _wait_until_searchable(
                xylem_mcp_url,
                ws1_workspace_id,
                ws1_auth_token,
                query=cap_name,
                qualified_name=qualified,
                mcp_timeout=mcp_timeout_standard,
            )

            # Now the real assertion: ws2 searching the exact name must NOT see it.
            ws2_text = await _search_tools_via_gateway(
                xylem_mcp_url,
                ws2_workspace_id,
                ws2_auth_token,
                query=cap_name,
                mcp_timeout=mcp_timeout_standard,
            )
            assert not _search_tools_hit(ws2_text, qualified), (
                f"LEAK: ws1 capability {qualified!r} is visible in ws2's "
                f"SearchTools. SearchTools must scope by the caller's "
                f"workspace. Result:\n{ws2_text[:400]}"
            )
        finally:
            await _teardown(f"{roots_capabilities_url}/mcp", caps_headers, cap_name)

    @pytest.mark.usefixtures("require_roots_geospatial_geoprocessing")
    async def test_owning_workspace_sees_own_and_global_tools(
        self,
        roots_capabilities_url: str,
        xylem_mcp_url: str,
        ws1_workspace_id: str,
        ws1_auth_token: str,
        mcp_timeout_standard: float,
        capability_payload: dict,
        served_endpoints: dict[str, str],
    ) -> None:
        """The owner sees its own private capability AND global tools.

        Guards against the fix over-filtering: workspace scoping must return the
        "public OR mine" union, not "mine only". ``roots-geospatial-geoprocessing_Buffer`` is
        a stable global (``workspace_id IS NULL``) in-cluster tool.
        """
        cap_name = capability_payload["name"]
        qualified = f"roots-mlops-capabilities_{cap_name}"
        caps_headers = {
            "X-Fangorn-Workspace": ws1_workspace_id,
            "Authorization": f"Bearer {ws1_auth_token}",
        }
        try:
            await _register_capability(
                roots_capabilities_url,
                ws1_workspace_id,
                ws1_auth_token,
                {
                    **_payload_for(served_endpoints[_WS1]),
                    "name": capability_payload["name"],
                },
            )

            # Own private capability is visible to its workspace (bounded poll to
            # absorb the register→refresh propagation delay).
            await _wait_until_searchable(
                xylem_mcp_url,
                ws1_workspace_id,
                ws1_auth_token,
                query=cap_name,
                qualified_name=qualified,
                mcp_timeout=mcp_timeout_standard,
            )

            # A global tool remains visible to the same caller.
            global_text = await _search_tools_via_gateway(
                xylem_mcp_url,
                ws1_workspace_id,
                ws1_auth_token,
                query="Buffer",
                mcp_timeout=mcp_timeout_standard,
            )
            assert _search_tools_hit(
                global_text, "roots-geospatial-geoprocessing_Buffer"
            ), (
                f"Global tool roots-geospatial-geoprocessing_Buffer not visible via SearchTools — "
                f"scoping dropped globally-visible tools. "
                f"Result:\n{global_text[:400]}"
            )
        finally:
            await _teardown(f"{roots_capabilities_url}/mcp", caps_headers, cap_name)


class TestCapabilityNameOwnership:
    """One workspace owns a capability name; the tool is keyed by the bare name."""

    async def test_another_workspace_cannot_register_a_name_in_use(
        self,
        roots_capabilities_url: str,
        ws1_workspace_id: str,
        ws1_auth_token: str,
        ws2_workspace_id: str,
        ws2_auth_token: str,
        capability_payload: dict,
        served_endpoints: dict[str, str],
    ) -> None:
        cap_name = capability_payload["name"]
        mcp_url = f"{roots_capabilities_url}/mcp"
        ws1_headers = {
            "X-Fangorn-Workspace": ws1_workspace_id,
            "Authorization": f"Bearer {ws1_auth_token}",
        }
        ws2_headers = {
            "X-Fangorn-Workspace": ws2_workspace_id,
            "Authorization": f"Bearer {ws2_auth_token}",
        }
        try:
            await _register_capability(
                roots_capabilities_url,
                ws1_workspace_id,
                ws1_auth_token,
                {**_payload_for(served_endpoints[_WS1]), "name": cap_name},
            )
            # The endpoint does not exist: the name is refused before anything
            # reads it, as a build learns before it spends time on a deploy.
            refusals = []
            async with create_mcp_session(
                mcp_url, ws2_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                for candidate in (False, True):
                    refusals.append(
                        await session.call_tool(
                            name="RegisterCapability",
                            arguments={
                                **_payload_for("no-such-endpoint"),
                                "name": cap_name,
                                "candidate": candidate,
                            },
                        )
                    )
            for refused in refusals:
                text = get_mcp_text(refused)
                assert refused.isError, text
                assert "already used by another workspace" in text, text
                assert ws1_workspace_id not in text, text

            async with create_mcp_session(
                mcp_url, ws1_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                listed = await session.call_tool(name="ListCapabilities", arguments={})
            assert cap_name in get_mcp_text(listed)
        finally:
            await _teardown(mcp_url, ws1_headers, cap_name)

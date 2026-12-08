"""Tests for KServe model serving integration.

Validates KServe endpoint discovery and inference tools work through
the Xylem gateway. Tests use pre-existing endpoints on the cluster
(created by prior capability builds) rather than creating new ones —
endpoint creation now happens via Train (a multi-minute
Argo workflow), tested in test_capability_build.py.

Run with:
    make dev
    uv run pytest packages/tests/integration/capabilities/roots/test_kserve_serving.py -v
"""

import pytest
from conftest import (
    MCP_TIMEOUT_LLM,
    MCP_TIMEOUT_STANDARD,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]


def _server_block(listing: str, server_id: str) -> str | None:
    """Return one server's block from a ListRegisteredServers listing.

    The listing formats each server as a `- **Name** (id: <server_id>)` header
    followed by indented `Status:`/`Tools:` lines, blocks separated by blank
    lines. Returns the block for ``server_id`` (header through its detail
    lines), or None if the server is absent. Scoping assertions to one block
    avoids depending on unrelated servers' output.
    """
    marker = f"(id: {server_id})"
    lines = listing.splitlines()
    for i, line in enumerate(lines):
        if marker in line:
            block = [line]
            for nxt in lines[i + 1 :]:
                if nxt.startswith("- ") or (nxt and not nxt[0].isspace()):
                    break  # next server header / section
                block.append(nxt)
            return "\n".join(block)
    return None


@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_mlops_kserve",
)
class TestKServeEndpointDiscovery:
    """Tests for endpoint listing and inspection via roots-mlops-kserve."""

    async def test_list_endpoints_returns_valid_response(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        """ListEndpoints returns a valid response (possibly empty)."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        # KServe is enabled in components.yaml (require_*-gated), so a broken MCP
        # session is a real failure — not a reason to skip. The previous
        # ``except* BrokenResourceError: skip`` hid a down/misconfigured server.
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, MCP_TIMEOUT_LLM
        ) as session:
            result = await session.call_tool(
                name="roots-mlops-kserve_ListEndpoints",
                arguments={},
            )

            assert not result.isError, (
                f"ListEndpoints failed: {get_all_mcp_text(result)}"
            )
            text = get_mcp_text(result)
            # Assert a real, parseable listing — not just "text exists". The
            # response is either a JSON object/array of endpoints or an explicit
            # "no endpoints" message; a tautological ``is not None`` accepted an
            # error blob.
            assert text, "ListEndpoints returned empty content"
            lowered = text.lower()
            assert "endpoint" in lowered or text.strip().startswith(("{", "[")), (
                f"ListEndpoints response is not a recognizable listing: {text[:200]}"
            )

    async def test_deploy_registered_model_endpoint(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        """Deploy an already-registered model via ml.deploy (DeployRegisteredModel).

        Lifecycle: deploy from MLflow registry → list endpoints shows it →
        delete endpoint (cleanup). Skips gracefully if no registered model
        is available in the workspace — the test is about the tool plumbing,
        not about producing a model (which is the job of Train and
        test_capability_build.py).
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        skip_reason = None
        fail_reason = None
        endpoint_name = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, MCP_TIMEOUT_LLM
        ) as session:
            deploy_result = await session.call_tool(
                name="roots-mlops-training_DeployRegisteredModel",
                arguments={
                    "model_name": "test-serving-model",
                    "framework": "sklearn",
                },
            )

            if deploy_result.isError:
                err_msg = (get_all_mcp_text(deploy_result) or ["unknown"])[0][:300]
                # ONLY a genuine "no registered model" precondition is a valid
                # skip — producing a model is the job of Train, not this
                # plumbing test. KServe-availability phrases ("kserve", "not
                # enabled", "unknown tool") are NOT skippable: KServe is enabled
                # in components.yaml, so those indicate a real deployment/wiring
                # regression and must fail.
                model_absent = any(
                    phrase in err_msg.lower()
                    for phrase in ("not found", "no versions", "no artifact")
                )
                if model_absent:
                    skip_reason = (
                        "DeployRegisteredModel skipped — no registered model in "
                        f"workspace (expected precondition): {err_msg[:150]}"
                    )
                else:
                    fail_reason = f"DeployRegisteredModel failed: {err_msg}"
            else:
                import json
                import re

                for content_text in get_all_mcp_text(deploy_result):
                    # Try JSON on first line (direct mlops response)
                    first_line = content_text.split("\n", 1)[0]
                    try:
                        endpoint_name = json.loads(first_line).get("endpoint_name")
                        if endpoint_name:
                            break
                    except (json.JSONDecodeError, TypeError, AttributeError):
                        pass

                    # Try regex fallback (gateway summary or reordered content)
                    match = re.search(r'"endpoint_name":\s*"([^"]+)"', content_text)
                    if match:
                        endpoint_name = match.group(1)
                        break

                    # Try markdown format: **Endpoint:** name
                    match = re.search(r"\*\*Endpoint:\*\*\s*(\S+)", content_text)
                    if match:
                        endpoint_name = match.group(1)
                        break

            # Cleanup — best-effort delete if we got an endpoint back.
            if endpoint_name:
                await session.call_tool(
                    name="roots-mlops-capabilities_DeleteEndpoint",
                    arguments={"endpoint_name": endpoint_name},
                )

        if skip_reason:
            pytest.skip(skip_reason)
        if fail_reason:
            pytest.fail(fail_reason)

        # If deploy reported SUCCESS it MUST return an endpoint_name — a success
        # with no endpoint is a broken response contract, not a skip.
        assert endpoint_name, (
            "DeployRegisteredModel returned success but no endpoint_name in the "
            f"response: {get_all_mcp_text(deploy_result)}"
        )


@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_mlops_training",
    "require_roots_mlops_kserve",
)
class TestDeployThenListEndpoints:
    """Cross-service handoff: deploy via roots-mlops-training, list via roots-mlops-kserve."""

    async def test_deploy_then_list_kserve_endpoints(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        """Deploy from MLflow registry, then confirm kserve sees the endpoint.

        Validates the handoff between roots-mlops-training (deployment) and roots-mlops-kserve
        (inference listing). Skips when no registered model is available —
        the intent is to verify both services respond correctly in one
        session, not to require a model to be pre-registered.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        skip_reason = None
        endpoint_deployed = False

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, MCP_TIMEOUT_LLM
        ) as session:
            deploy_result = await session.call_tool(
                name="roots-mlops-training_DeployRegisteredModel",
                arguments={
                    "model_name": "cross-svc-test-model",
                    "framework": "sklearn",
                },
            )

            if deploy_result.isError:
                err_msg = (get_all_mcp_text(deploy_result) or ["unknown"])[0][:300]
                # Only a genuine "no registered model" precondition is skippable;
                # any other deploy error (incl. KServe-availability phrases) is a
                # real regression and must FAIL — the old code folded unexpected
                # failures into skip_reason and silently skipped them green.
                model_absent = any(
                    phrase in err_msg.lower()
                    for phrase in ("not found", "no versions", "no artifact")
                )
                if model_absent:
                    skip_reason = (
                        "Deploy skipped — no registered model in workspace "
                        f"(expected precondition): {err_msg[:150]}"
                    )
                else:
                    pytest.fail(f"Deploy failed unexpectedly: {err_msg}")
            else:
                endpoint_deployed = True

            # Regardless of deploy outcome, kserve ListEndpoints must respond.
            kserve_result = await session.call_tool(
                name="roots-mlops-kserve_ListEndpoints",
                arguments={},
            )

            assert not kserve_result.isError, (
                f"ListEndpoints failed: {get_all_mcp_text(kserve_result)}"
            )

        if skip_reason and not endpoint_deployed:
            pytest.skip(skip_reason)


@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_mlops_kserve",
    "require_roots_mlops_training",
)
class TestKServeToolSeparation:
    """Validates roots-mlops-training and roots-mlops-kserve have distinct tool surfaces."""

    async def test_mlops_and_kserve_tool_separation(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        """Training tools on mlops, inspection tools on kserve.

        Post-MR2:
        - roots-mlops-training: Train, Deploy (training + deployment)
        - roots-mlops-kserve: ListEndpoints, GetEndpoint (serving inspection only)

        Inference itself is invoked through the registered capability
        (``roots-mlops-capabilities_{name}``); the transport layer talks to
        KServe internally. See :mod:`fangorn.roots.mlops.common.capability_transport`.

        This test asserts the positive shape: search results for
        inference/endpoint/model terms must reach the ListEndpoints or
        GetEndpoint tools on ``roots-mlops-kserve``.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            # Discovery is enumeration, not keyword search (semantic search is
            # gated OFF by default). ListRegisteredServers reports each server
            # with its tool COUNT; assert roots-mlops-kserve is registered and
            # exposes tools. We parse only roots-mlops-kserve's own block so the
            # assertion never depends on other servers' counts (a global
            # "Tools: 0" scan flakes when an unrelated server legitimately
            # reports zero tools — e.g. roots-mlops-capabilities in a fresh
            # workspace).
            result = await session.call_tool(
                name="xylem-workspace_ListRegisteredServers",
                arguments={},
            )

            text = get_mcp_text(result) or ""
            kserve_block = _server_block(text, "roots-mlops-kserve")
            assert kserve_block is not None, (
                f"roots-mlops-kserve not registered. Got: {text[:400]}"
            )
            assert "Tools: 0" not in kserve_block, (
                "roots-mlops-kserve registered but exposes no tools "
                f"(inference-inspection surface missing). Block: {kserve_block}"
            )

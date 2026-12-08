"""Runtime contract: tool_group enumeration backs data.sources / capabilities.

The SDK's ``data.sources`` and ``capabilities`` namespaces are populated by
enumerating the gateway for a structural ``tool_group`` (``data-layers`` /
``capabilities``). If the servers on the live cluster aren't tagged with the
group the SDK filters on, enumeration silently returns empty and the agent
can't discover any external sources / capabilities (this bit us once when
nyctransit wasn't tagged, and again when the capabilities server registered
with tool_group=NULL and the agent hallucinated capability names).

This verifies that contract where it actually has to hold — against the running
gateway via ``GET /gateway/tools?tool_group=...`` — rather than by parsing the
helm chart's configmap file from inside the entmoot unit suite (which coupled
the SDK's tests to the chart's template layout; see MR-376 review). Here we
assert the deployed servers honor the canonical group values.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_tool_group_contract.py -v
"""

import httpx
import pytest

from fangorn.heartwood.models import ServerToolGroup

# The structural tool_group values the SDK filters on come from the single
# canonical definition in heartwood (``ServerToolGroup``) — no hand-copied
# literal to drift out of step with the registry/configmap. This test proves
# the live registry actually carries them.
_DATA_SOURCE_TOOL_GROUP = ServerToolGroup.DATA_LAYERS.value
_CAPABILITY_TOOL_GROUP = ServerToolGroup.CAPABILITIES.value

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_xylem"),
]


def _results(payload: object) -> list[dict]:
    """Normalize the /gateway/tools enumerate payload to a list of result dicts."""
    if isinstance(payload, dict):
        return payload.get("results", [])
    if isinstance(payload, list):
        return payload
    return []


class TestToolGroupEnumerationContract:
    async def test_data_layers_tools_are_enumerable(
        self,
        require_roots_geospatial_esri_1: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Enumerating tool_group=data-layers returns external data-source tools.

        This is the exact call ``SDKToolInvoker.list_sources`` makes to populate
        ``data.sources``. An empty result means the data-source servers on the
        cluster aren't tagged ``data-layers`` — the SDK would show the agent no
        external sources at all.
        """
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/tools",
            params={"tool_group": _DATA_SOURCE_TOOL_GROUP},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )
        assert response.status_code == 200, response.text
        results = _results(response.json())
        assert results, (
            "Enumerating tool_group=data-layers returned no tools — external "
            "data-source servers (esri/ogc/…) are not tagged 'data-layers' on "
            "the cluster, so data.sources would be empty and the agent could "
            "discover no external sources."
        )
        # The gateway's tool_group filter is "global (NULL) OR this group"
        # (postgres_registry._build_search_filters): ungrouped in-platform
        # compute servers (analytics/spatial, tool_group=NULL) are globally
        # visible and ride along every group query — the SDK's list_sources
        # drops them client-side (invoker.py). So NULL is expected here; what
        # must hold is (a) the data-layers tag is real (present) and (b) no
        # OTHER named group leaks in (which would mean the filter was ignored).
        # Assert on the non-NULL groups only.
        named_groups = {(r.get("server") or {}).get("tool_group") for r in results} - {
            None
        }
        assert named_groups == {_DATA_SOURCE_TOOL_GROUP}, (
            f"Expected '{_DATA_SOURCE_TOOL_GROUP}' as the only named group "
            f"(NULL = globally-visible compute servers, dropped by the SDK); "
            f"got {named_groups}. Either the data-source servers aren't tagged "
            f"'{_DATA_SOURCE_TOOL_GROUP}', or another group leaked (filter ignored)."
        )

    async def test_capabilities_server_carries_its_group(
        self,
        require_roots_mlops_capabilities: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """The capabilities server is tagged tool_group=capabilities.

        ``capabilities`` enumeration filters on this group; if the capabilities
        server registers with tool_group=NULL its dynamically-built capability
        tools are invisible and the agent invents names. We assert the server is
        registered under the group (its management tools — Register/Delete/
        ListCapabilities — share the group even when no capability is built yet).

        Gated by ``require_roots_mlops_capabilities``: the chart renders this server's
        Deployment *and* its registry entry only when the effective MLOps switch
        is on, so on an MLOps-off profile there is nothing to tag (skip). With
        MLOps on, the fixture FAILS if the server is missing — so a real
        regression still breaks the build.
        """
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/tools",
            params={"tool_group": _CAPABILITY_TOOL_GROUP},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )
        assert response.status_code == 200, response.text
        results = _results(response.json())
        assert results, (
            "Enumerating tool_group=capabilities returned no tools — the "
            "capabilities server is not tagged 'capabilities' on the cluster, "
            "so the capabilities namespace would be empty and a code-native "
            "agent could not discover trained capabilities."
        )
        # As with data-layers: the gateway filter also matches NULL-group
        # (globally-visible) servers, which the SDK re-filters out client-side.
        # Assert the capabilities tag is present and no other named group leaks.
        named_groups = {(r.get("server") or {}).get("tool_group") for r in results} - {
            None
        }
        assert named_groups == {_CAPABILITY_TOOL_GROUP}, (
            f"Expected '{_CAPABILITY_TOOL_GROUP}' as the only named group "
            f"(NULL = globally-visible servers, dropped by the SDK); got "
            f"{named_groups}. Either the capabilities server isn't tagged "
            f"'{_CAPABILITY_TOOL_GROUP}', or another group leaked (filter ignored)."
        )

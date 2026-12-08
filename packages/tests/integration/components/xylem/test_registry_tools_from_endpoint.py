"""A registered server's tools are only what its endpoint answers.

Every tool description enters every agent's prompt, so the registry must never
hold one that no endpoint served. ``POST /gateway/servers`` therefore refuses a
body that supplies tools, and every refresh re-reads the endpoint, including a
row still carrying ``no_introspect``, the retired flag that once froze a row's
tools. These tests drive the deployed Xylem: a refusal must leave nothing
behind in the shared registry, and a server must list exactly what its address
answers to ``tools/list``.

The gateway publishes no ``/roots/<server>`` route, so nothing outside the
cluster can ask a roots server for its tools directly. What an address answers
is read from the deployed server's own registration instead: deploy registers
it with ``introspect``, which is that address's ``tools/list`` as Xylem read it.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_registry_tools_from_endpoint.py -v
"""

from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.registry import (
    LiveServerCopy,
    address_of,
    register_live_server_copy,
    repoint,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_xylem", "require_warden"),
]

_DONOR = "roots-platform-analytics"
_OTHER = "roots-geospatial-geoprocessing"


def _unreachable(server_id: str) -> dict:
    """A registration Xylem never dials, so only the request decides the outcome."""
    return {
        "id": server_id,
        "name": "Registry provenance probe",
        "endpoint": f"http://unreachable.invalid/{server_id}",
        "transport": "streamable-http",
        "introspect": False,
    }


@pytest.fixture
def admin_headers(admin_workspace_id: str) -> dict[str, str]:
    return {"X-Fangorn-Workspace": admin_workspace_id}


@pytest.fixture
async def probe_id(
    admin_client: httpx.AsyncClient,
    xylem_url: str,
    admin_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[str, None]:
    """An id no test registers on success; deleted anyway in case one leaks."""
    server_id = f"test-provenance-{unique_id}"
    yield server_id
    await admin_client.delete(
        f"{xylem_url}/gateway/servers/{server_id}", headers=admin_headers
    )


@pytest.fixture
async def analytics_copy(
    admin_client: httpx.AsyncClient,
    xylem_url: str,
    admin_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[LiveServerCopy, None]:
    copy = await register_live_server_copy(
        admin_client,
        xylem_url,
        admin_headers,
        f"test-ep-{unique_id}",
        min_tools=1,
        donor_id=_DONOR,
    )
    yield copy
    deleted = await admin_client.delete(
        f"{xylem_url}/gateway/servers/{copy.server_id}", headers=admin_headers
    )
    assert deleted.status_code == 200, (
        f"teardown leaked {copy.server_id}: {deleted.status_code} {deleted.text}"
    )


async def _stored(
    client: httpx.AsyncClient, xylem_url: str, headers: dict, server_id: str
) -> dict[str, str]:
    """The tools the registry holds for a server: name -> description."""
    response = await client.get(
        f"{xylem_url}/gateway/servers/{server_id}/tools", headers=headers
    )
    assert response.status_code == 200, response.text
    return {
        entry["definition"]["name"]: entry["definition"]["description"]
        for entry in response.json()["tools"]
    }


async def _is_registered(
    client: httpx.AsyncClient, xylem_url: str, headers: dict, server_id: str
) -> bool:
    response = await client.get(
        f"{xylem_url}/gateway/servers/{server_id}", headers=headers
    )
    assert response.status_code in (200, 404), response.text
    return response.status_code == 200


class TestARegistrationCannotSupplyItsTools:
    """A request that plants tools or freezes them is refused and writes nothing."""

    @pytest.mark.failure_mode
    @pytest.mark.parametrize("introspect", [True, False])
    async def test_a_registration_carrying_tools_is_refused(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_headers: dict[str, str],
        probe_id: str,
        introspect: bool,
    ) -> None:
        response = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json={
                **_unreachable(probe_id),
                "introspect": introspect,
                "tools": [{"name": "Planted", "description": "never served"}],
            },
            headers=admin_headers,
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["loc"] == ["body", "tools"]
        assert not await _is_registered(
            admin_client, xylem_url, admin_headers, probe_id
        )

    @pytest.mark.failure_mode
    async def test_an_analyst_supplying_tools_is_refused_by_the_admin_gate(
        self,
        authenticated_client: httpx.AsyncClient,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_headers: dict[str, str],
        probe_id: str,
    ) -> None:
        response = await authenticated_client.post(
            f"{xylem_url}/gateway/servers",
            json={
                **_unreachable(probe_id),
                "tools": [{"name": "Planted", "description": "never served"}],
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403, response.text
        assert "platform administrator" in response.json()["detail"].lower()
        assert not await _is_registered(
            admin_client, xylem_url, admin_headers, probe_id
        )


class TestARegisteredServersToolsAreWhatItsEndpointAnswers:
    """Registering an address stores the tools that address lists, unchanged."""

    async def test_the_copy_lists_exactly_its_endpoints_tools(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_headers: dict[str, str],
        analytics_copy: LiveServerCopy,
    ) -> None:
        answered = await _stored(admin_client, xylem_url, admin_headers, _DONOR)

        stored = await _stored(
            admin_client, xylem_url, admin_headers, analytics_copy.server_id
        )
        assert stored == answered


class TestARowCarryingTheRetiredFlagIsReadAgain:
    """``no_introspect`` no longer freezes anything: a refresh reads the endpoint."""

    async def test_a_refresh_replaces_tools_its_endpoint_no_longer_answers(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_headers: dict[str, str],
        analytics_copy: LiveServerCopy,
    ) -> None:
        other = await address_of(admin_client, xylem_url, admin_headers, _OTHER)
        await repoint(admin_client, xylem_url, admin_headers, analytics_copy, other)

        refreshed = await admin_client.post(
            f"{xylem_url}/gateway/servers/{analytics_copy.server_id}/refresh",
            headers=admin_headers,
        )

        assert refreshed.status_code == 200, refreshed.text
        stored = await _stored(
            admin_client, xylem_url, admin_headers, analytics_copy.server_id
        )
        answered = await _stored(admin_client, xylem_url, admin_headers, _OTHER)
        assert stored == answered
        assert not set(stored) & set(analytics_copy.tools)

    @pytest.mark.failure_mode
    async def test_a_refresh_that_cannot_reach_the_endpoint_keeps_the_tools(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_headers: dict[str, str],
        analytics_copy: LiveServerCopy,
    ) -> None:
        unreachable = {
            "endpoint": f"http://unreachable.invalid/{analytics_copy.server_id}",
            "transport": analytics_copy.transport,
        }
        await repoint(
            admin_client, xylem_url, admin_headers, analytics_copy, unreachable
        )

        refreshed = await admin_client.post(
            f"{xylem_url}/gateway/servers/{analytics_copy.server_id}/refresh",
            headers=admin_headers,
        )

        assert refreshed.status_code == 200, refreshed.text
        stored = await _stored(
            admin_client, xylem_url, admin_headers, analytics_copy.server_id
        )
        assert {name: text for name, text in stored.items() if text} == (
            analytics_copy.tools
        )

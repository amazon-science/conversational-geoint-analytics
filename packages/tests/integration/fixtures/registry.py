"""Register a test-owned copy of a live MCP server.

A registry row's tools are only what its endpoint answers: ``POST
/gateway/servers`` refuses a body that supplies them. A test that needs a
server with tools of its own therefore registers a second row at the address
of a server the deploy already registered, and lets Xylem read them. The copy
lives under a test-owned id, so deleting it removes every trace.

While a copy is live the registry holds a duplicate of the donor: same
endpoint, same tool names, all of them unscoped. Anything enumerating
gateway-wide tools concurrently (the combined ``/mcp`` list, search counts,
the unscoped audit) sees the duplicates for that window, so no test may
assert exact counts or name uniqueness across the whole registry.
"""

import httpx
from pydantic import BaseModel


class LiveServerCopy(BaseModel):
    """A registered copy of a live server and the tools Xylem read from it.

    Attributes:
        server_id: The copy's test-owned id.
        endpoint: The donor address the copy was registered at.
        transport: The donor's transport.
        headers: Workspace headers the copy was registered with.
        tools: Each introspected tool name mapped to its advertised
            description, every one non-empty.
    """

    server_id: str
    endpoint: str
    transport: str
    headers: dict[str, str]
    tools: dict[str, str]

    def registration(self) -> dict:
        """The body that registers this copy, also what re-registers it.

        ``global`` keeps the copy's tools unscoped, so a reader in any
        workspace sees them and curating one takes the platform role.
        """
        return {
            "id": self.server_id,
            "name": f"Test copy of {self.endpoint}",
            "endpoint": self.endpoint,
            "transport": self.transport,
            "introspect": True,
            "metadata": {"global": True},
        }


async def _donor(
    client: httpx.AsyncClient,
    xylem_url: str,
    headers: dict[str, str],
    min_tools: int,
    donor_id: str | None,
) -> tuple[str, str]:
    """Pick the smallest healthy deployed server whose endpoint a copy can read.

    A donor is one Xylem introspects and that does not rewrite its own tool
    set at runtime, so two reads of it agree. Another test's copy is never
    a donor: it can be deleted between this read and the registration. Of
    those, the one with the fewest tools wins, since every live copy adds
    its donor's whole tool set to the shared registry. ``donor_id`` names
    the donor instead, for a test that calls one of its tools.

    Returns:
        The donor's endpoint and transport.

    Raises:
        AssertionError: No registered server qualifies.
    """
    listed = await client.get(
        f"{xylem_url}/gateway/servers", params={"limit": 100}, headers=headers
    )
    assert listed.status_code == 200, listed.text
    candidates: list[dict] = []
    for server in listed.json()["items"]:
        if server["health_status"] != "healthy" or server["id"].startswith("test-"):
            continue
        if donor_id is not None and server["id"] != donor_id:
            continue
        ops = await client.get(
            f"{xylem_url}/gateway/servers/{server['id']}/operations",
            headers=headers,
        )
        if ops.status_code != 200:
            continue
        body = ops.json()
        metadata = body["metadata"]
        if metadata.get("self_publishing"):
            continue
        if body["total_tool_count"] >= min_tools:
            candidates.append(body)
    assert candidates, (
        f"no healthy introspected server {donor_id or ''} with at least "
        f"{min_tools} tools is registered; a test-owned copy needs a live MCP "
        "endpoint to read"
    )
    donor = min(candidates, key=lambda body: body["total_tool_count"])
    return donor["endpoint"], donor["transport"]


async def register_live_server_copy(
    client: httpx.AsyncClient,
    xylem_url: str,
    headers: dict[str, str],
    server_id: str,
    *,
    min_tools: int,
    donor_id: str | None = None,
) -> LiveServerCopy:
    """Register ``server_id`` at a live donor's address and read its tools.

    The caller owns the copy and must delete it. If anything after the
    registration fails, the copy is deleted before the error propagates,
    since a fixture that raises before ``yield`` never reaches its teardown.

    Args:
        client: A platform-admin client.
        xylem_url: Xylem's base URL.
        headers: Workspace headers to register with.
        server_id: The copy's id, unique to the test.
        min_tools: How many described tools the test needs.
        donor_id: The deployed server to copy; the smallest qualifying one
            when omitted.

    Returns:
        The registered copy.
    """
    endpoint, transport = await _donor(client, xylem_url, headers, min_tools, donor_id)
    copy = LiveServerCopy(
        server_id=server_id,
        endpoint=endpoint,
        transport=transport,
        headers=headers,
        tools={},
    )
    created = await client.post(
        f"{xylem_url}/gateway/servers", json=copy.registration(), headers=headers
    )
    assert created.status_code == 201, f"copy registration failed: {created.text}"
    try:
        listed = await client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools", headers=headers
        )
        assert listed.status_code == 200, listed.text
        tools = {
            entry["definition"]["name"]: entry["definition"]["description"]
            for entry in listed.json()["tools"]
            if entry["definition"]["description"]
        }
        assert len(tools) >= min_tools, (
            f"introspection read {len(tools)} described tools from {endpoint}; "
            f"the test needs {min_tools}"
        )
    except BaseException:
        await client.delete(f"{xylem_url}/gateway/servers/{server_id}", headers=headers)
        raise
    return copy.model_copy(update={"tools": tools})


async def repoint(
    client: httpx.AsyncClient,
    xylem_url: str,
    headers: dict,
    copy: LiveServerCopy,
    address: dict[str, str],
) -> None:
    """Move a copy to another address and give it the retired flag.

    An edit does not re-read tools, so the row keeps serving the donor's
    tools from an address that answers others: what a row frozen with
    ``no_introspect`` looked like.
    """
    response = await client.patch(
        f"{xylem_url}/gateway/servers/{copy.server_id}",
        json={
            **address,
            "metadata": {**copy.registration()["metadata"], "no_introspect": True},
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text


async def address_of(
    client: httpx.AsyncClient, xylem_url: str, headers: dict, server_id: str
) -> dict[str, str]:
    """A registered server's endpoint and transport, as an edit body."""
    response = await client.get(
        f"{xylem_url}/gateway/servers/{server_id}/operations", headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    return {"endpoint": body["endpoint"], "transport": body["transport"]}

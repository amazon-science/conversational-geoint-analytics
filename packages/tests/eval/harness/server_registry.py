"""Registered MCP servers, used to tell a real outage from an invented name.

The gateway answers ``Server <name> not found`` both when a real server is
down and when the agent made the name up. Diagnostics treat the first as
INFRA and the second as an unknown tool (TOOL), so a live run fetches Xylem's
server inventory once and hands it to ``run_diagnostics``. The fetch is
best-effort: on any failure diagnostics fall back to name-shape heuristics
(``diagnostics.is_real_server``).
"""

from typing import Any

import httpx

from packages.tests.eval.harness.live_agents import build_headers

# Xylem's page-size ceiling for GET /gateway/servers.
_PAGE_LIMIT = 100
# Stop after this many pages; the inventory is tens of servers, not thousands.
_MAX_PAGES = 20


def xylem_base_url(config: Any) -> str:
    """Xylem REST base: the direct in-cluster URL, else through the gateway."""
    direct = str(getattr(config, "xylem_url", "") or "").rstrip("/")
    if direct:
        return direct
    gateway = str(getattr(config, "gateway_url", "") or "http://localhost:3000")
    return f"{gateway.rstrip('/')}/xylem"


async def fetch_registered_servers(
    config: Any,
    token: str | None,
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float = 10.0,
) -> frozenset[str] | None:
    """Ids and names of every server registered with Xylem, or None.

    Args:
        config: Eval config (``xylem_url`` / ``gateway_url`` / ``workspace_id``).
        token: Bearer token for the gateway, or None.
        client: An httpx client to reuse (tests); one is created when omitted.
        timeout: Per-request timeout in seconds.

    Returns:
        Server ids and display names, or None if the inventory could not be
        read (callers then rely on the fallback heuristics).
    """
    url = f"{xylem_base_url(config)}/api/v1/gateway/servers"
    headers = build_headers(token, str(getattr(config, "workspace_id", "") or ""))
    owned = client is None
    http = client or httpx.AsyncClient(timeout=timeout)
    names: set[str] = set()
    try:
        cursor: str | None = None
        for _ in range(_MAX_PAGES):
            params: dict[str, Any] = {"limit": _PAGE_LIMIT}
            if cursor:
                params["cursor"] = cursor
            response = await http.get(url, headers=headers, params=params)
            response.raise_for_status()
            page = response.json()
            for server in page.get("items", []):
                for key in ("id", "name"):
                    value = server.get(key)
                    if value:
                        names.add(str(value))
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor:
                break
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if owned:
            await http.aclose()
    return frozenset(names)

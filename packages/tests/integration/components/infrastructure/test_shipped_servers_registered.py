"""Every server the release ships is registered.

register-servers reads the chart's server-registry ConfigMap and fails the
deploy when a platform server, or Xylem's own workspace server, is not
registered. A server whose component is tagged external only warns, since its
public host may be down. This reads the same ConfigMap from the cluster and the
registry from Xylem, so a deploy that went on without one of its servers fails
here, by name.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/infrastructure/test_shipped_servers_registered.py -v
"""

from __future__ import annotations

import json
import os

import httpx
import pytest
from fixtures._cluster import kubectl_json

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_xylem"),
]

PLATFORM_NAMESPACE = os.getenv("FANGORN_PLATFORM_NAMESPACE", "fangorn-platform")
SERVER_REGISTRY = "fangorn-server-registry"
XYLEM_WORKSPACE_SERVER = "xylem-workspace"


def _shipped_servers() -> list[dict]:
    configmap = kubectl_json(
        "get", "configmap", SERVER_REGISTRY, "-n", PLATFORM_NAMESPACE
    )
    return json.loads(configmap["data"]["servers.json"])


async def _registered_ids(client: httpx.AsyncClient, xylem_url: str) -> set[str]:
    ids: set[str] = set()
    params: dict[str, str | int] = {"limit": 100}
    while True:
        page = await client.get(f"{xylem_url}/gateway/servers", params=params)
        assert page.status_code == 200, page.text
        body = page.json()
        ids |= {server["id"] for server in body["items"]}
        if not body["has_more"]:
            return ids
        params["cursor"] = body["next_cursor"]


class TestTheReleasesServersAreRegistered:
    async def test_every_platform_server_is_registered(
        self, admin_client: httpx.AsyncClient, xylem_url: str
    ) -> None:
        platform = {s["id"] for s in _shipped_servers() if not s["external"]}

        missing = platform | {XYLEM_WORKSPACE_SERVER}
        missing -= await _registered_ids(admin_client, xylem_url)

        assert missing == set()

    def test_every_entry_says_whether_it_is_external(self) -> None:
        untagged = [s["id"] for s in _shipped_servers() if "external" not in s]

        assert untagged == []

"""ESRI and OGC servers must name themselves after their registry id.

The gateway registers each server under its Helm entry's ``name`` (the
``servers.json`` ``id``), and the connector truncates its generated tool names
to fit ``64 - len(ROOTS_<TYPE>_SERVER_NAME) - 1`` characters. The env var
defaults to ``esri-mcp-server`` / ``ogc-mcp-server``, so an entry that omits it
gets a budget for the wrong id and its long tool names are dropped again.
"""

from __future__ import annotations

import pytest
import yaml
from helm_test_helpers import CLUSTERS_DIR

_TYPES = ("esri", "ogc")


def _server_entries() -> list[tuple[str, str, dict]]:
    entries = []
    for values_file in sorted(CLUSTERS_DIR.glob("*/values.yaml")):
        values = yaml.safe_load(values_file.read_text()) or {}
        roots = values.get("roots") or {}
        for server_type in _TYPES:
            for server in (roots.get(server_type) or {}).get("servers") or []:
                entries.append((values_file.parent.name, server_type, server))
    return entries


_ENTRIES = _server_entries()


class TestServerNameMatchesRegistryId:
    def test_entries_found(self):
        assert _ENTRIES

    @pytest.mark.parametrize(
        ("cluster", "server_type", "server"),
        _ENTRIES,
        ids=[f"{c}-{s['name']}" for c, _, s in _ENTRIES],
    )
    def test_server_name_env_equals_name(
        self, cluster: str, server_type: str, server: dict
    ):
        env_var = f"ROOTS_{server_type.upper()}_SERVER_NAME"
        env = server.get("env") or {}

        assert env.get(env_var) == server["name"], (
            f"{cluster}: roots.{server_type} server {server['name']!r} must set "
            f"{env_var}: {server['name']}"
        )

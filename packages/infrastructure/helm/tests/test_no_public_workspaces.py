"""Render tests: the chart provisions no public workspaces.

A workspace's data is readable only by its members, so the chart renders no
``datasets.json`` and no values file carries ``publicWorkspaces``; datasets are
registered into a named workspace from ``DATASETS_FILE``.
"""

from __future__ import annotations

import yaml
from helm_test_helpers import CHART_PATH, CLUSTERS_DIR, render_local_env


def _server_registry(docs: list[dict]) -> dict:
    for d in docs:
        if d.get("kind") == "ConfigMap" and d["metadata"]["name"].endswith(
            "-server-registry"
        ):
            return d
    raise AssertionError("no server-registry ConfigMap rendered")


class TestNoPublicWorkspaces:
    def test_server_registry_carries_no_dataset_definitions(self):
        data = _server_registry(render_local_env())["data"]

        assert set(data) == {"servers.json", "config.json"}

    def test_a_leftover_override_seeds_nothing(self):
        """An operator's stale ``publicWorkspaces`` override is inert."""
        docs = render_local_env({
            "publicWorkspaces": [
                {"name": "Reference", "datasets": [{"dataset_id": "x"}]}
            ]
        })

        assert "datasets.json" not in _server_registry(docs)["data"]

    def test_no_values_file_declares_public_workspaces(self):
        files = [CHART_PATH / "values.yaml", *CLUSTERS_DIR.glob("*/values*.yaml")]

        assert files
        for path in files:
            assert "publicWorkspaces" not in (yaml.safe_load(path.read_text()) or {})

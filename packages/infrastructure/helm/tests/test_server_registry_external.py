"""Each servers.json entry says whether its component reaches a public host.

register-servers.sh fails a run when a server the release ships is not
registered, except one whose component config/components.yaml tags
``external``: its public host may only be unavailable, so that one warns. The
script reads the tag from the entry, so every entry must carry its component's,
read by the rule that turns external components off when an environment has no
public egress: a server is external to both gates or to neither.
"""

from __future__ import annotations

import json

import pytest
import yaml
from helm_test_helpers import COMPONENTS_FILE, render_local_env


def _registry(docs: list[dict]) -> dict[str, bool]:
    (configmap,) = [
        d
        for d in docs
        if d.get("kind") == "ConfigMap"
        and d["metadata"]["name"].endswith("-server-registry")
    ]
    servers = json.loads(configmap["data"]["servers.json"])
    return {server["id"]: server["external"] for server in servers}


class TestServersJsonCarriesTheExternalTag:
    def test_each_server_carries_its_components_tag(self) -> None:
        components = yaml.safe_load(COMPONENTS_FILE.read_text())["components"]

        registry = _registry(render_local_env())

        assert registry == {
            server_id: (components.get(server_id) or {}).get("external") is True
            for server_id in registry
        }
        assert set(registry.values()) == {True, False}


class TestTheRegistryAndTheEgressGateReadOneTag:
    @pytest.mark.parametrize("tag", [True, 1, "yes"])
    def test_a_truthy_tag_is_external_to_both(self, tag: object) -> None:
        tagged = {"components": {"roots-geospatial-geoprocessing": {"external": tag}}}
        no_egress = {**tagged, "connectors": {"externalDataEnabled": False}}

        registry = _registry(render_local_env(tagged))
        no_egress_registry = _registry(render_local_env(no_egress))

        assert registry["roots-geospatial-geoprocessing"] is True
        assert "roots-geospatial-geoprocessing" not in no_egress_registry

    @pytest.mark.parametrize("tag", [False, 0])
    def test_a_falsy_tag_is_internal_to_both(self, tag: object) -> None:
        tagged = {"components": {"roots-geospatial-geoprocessing": {"external": tag}}}
        no_egress = {**tagged, "connectors": {"externalDataEnabled": False}}

        registry = _registry(render_local_env(tagged))
        no_egress_registry = _registry(render_local_env(no_egress))

        assert registry["roots-geospatial-geoprocessing"] is False
        assert no_egress_registry["roots-geospatial-geoprocessing"] is False

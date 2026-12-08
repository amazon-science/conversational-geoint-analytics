"""The gateway publishes no `/roots/*` route unless `roots.exposeDirectRoutes` is set.

A direct route lets any caller hand a roots server whatever dataset location it
likes, skipping the resolution Xylem does against the caller's workspace. Xylem
reaches roots on in-cluster service URLs, so the platform needs none of them.

Every environment is rendered the way its deploy composes it — the AWS specs
through ``render_invariants.render_gateway`` (what ``helm-deploy-gateway.sh``
does), local through the script's ``MODE=local`` file list — so an overlay that
switches the routes back on fails here.
"""

from __future__ import annotations

import pytest
import yaml
from render_invariants import (
    CLUSTERS_DIR,
    COMPONENTS_FILE,
    DIRECT_ROOTS_ROUTES_ON,
    GATEWAY_CHART,
    render,
    render_gateway,
)

# Every gateway overlay, keyed by spec: values-review.yaml -> review.
SPECS = sorted(
    path.name.removeprefix("values-").split(".")[0]
    for path in GATEWAY_CHART.glob("values-*.yaml*")
)


def _render(spec: str, sets: dict[str, str] | None = None) -> list[dict]:
    if spec != "local":
        return render_gateway(spec, sets)
    return render(
        GATEWAY_CHART,
        [
            COMPONENTS_FILE,
            GATEWAY_CHART / "values-local.yaml",
            CLUSTERS_DIR / "local" / "values.yaml",
        ],
        sets,
        namespace="fangorn-gateway",
        release="fangorn-gateway",
    )


def _roots_routes(docs: list[dict]) -> set[str]:
    return {
        doc["metadata"]["name"]
        for doc in docs
        if doc.get("kind") == "HTTPRoute"
        for rule in doc["spec"].get("rules", [])
        for match in rule.get("matches", [])
        if match.get("path", {}).get("value", "").startswith("/roots/")
    }


def _roots_policy_targets(docs: list[dict]) -> set[str]:
    return {
        ref["name"]
        for doc in docs
        if doc.get("kind") == "BackendTrafficPolicy"
        for ref in doc["spec"].get("targetRefs", [])
        if ref["name"].startswith("fangorn-roots-")
    }


class TestDirectRoutesAreOffByDefault:
    def test_every_overlay_is_covered(self) -> None:
        assert {"local", "review", "integ", "template"} <= set(SPECS), SPECS

    def test_the_chart_default_renders_none(self) -> None:
        docs = render(GATEWAY_CHART, namespace="fangorn-gateway")
        assert not _roots_routes(docs)
        assert not _roots_policy_targets(docs)

    @pytest.mark.parametrize("spec", SPECS)
    def test_no_overlay_renders_a_roots_route(self, spec: str) -> None:
        docs = _render(spec)
        assert not _roots_routes(docs), (
            f"{spec} publishes direct roots routes {sorted(_roots_routes(docs))}; "
            f"they bypass Xylem's dataset resolution and must stay behind "
            f"roots.exposeDirectRoutes"
        )
        assert not _roots_policy_targets(docs), (
            f"{spec} renders traffic policies for roots routes it does not publish"
        )

    def test_no_cluster_values_file_turns_them_on(self) -> None:
        """clusters/local/values.yaml is layered last for local, outranking the
        gateway overlay; no clusters file may switch the routes on."""
        offenders = [
            str(path.relative_to(CLUSTERS_DIR))
            for path in sorted(CLUSTERS_DIR.glob("*/values.yaml"))
            if ((yaml.safe_load(path.read_text()) or {}).get("roots") or {}).get(
                "exposeDirectRoutes"
            )
        ]
        assert not offenders, offenders


class TestTheFlagTurnsThemOn:
    @pytest.mark.parametrize("spec", ["local", "review"])
    def test_routes_render_with_the_flag(self, spec: str) -> None:
        docs = _render(spec, DIRECT_ROOTS_ROUTES_ON)
        assert "fangorn-roots-geospatial-geoprocessing" in _roots_routes(docs)

    @pytest.mark.parametrize("spec", ["local", "review"])
    def test_every_route_gets_its_traffic_policy(self, spec: str) -> None:
        docs = _render(spec, DIRECT_ROOTS_ROUTES_ON)
        assert _roots_routes(docs) <= _roots_policy_targets(docs)

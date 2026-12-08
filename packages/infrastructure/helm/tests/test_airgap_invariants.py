"""Structural air-gap invariants, asserted as properties rather than lists.

The bug class these guard: an artifact is declared in one place and consumed in
another, with nothing forcing the two to agree. A manifest ships an image while
the install never redirects that chart at the mirror; a chart's own CR overrides
the registry its controller pinned; the gateway and the platform chart are handed
different server lists, so routes point at Services nothing creates.

Fixing each instance is necessary but not sufficient: the next one looks
different and lands the same way. These tests assert the *properties* instead, so
a newly added image, chart, or server is covered without anyone remembering to
add it to a list:

  1. With a private registry configured, NO rendered image may point anywhere else.
  2. Every HTTPRoute must have a Service backing it in the same render.

Both are cheap `helm template` renders — no cluster, no network.

The property functions themselves live in `helm/render_invariants.py`, not here:
`scripts/_preflight.sh` asserts the same ones against a live environment before a
deploy, so there is one definition and two callers. This module supplies the
environments CI renders; the preflight bridge supplies the one being deployed.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import CHART_PATH, CLUSTERS_DIR, COMPONENTS_FILE
from render_invariants import (
    GATEWAY_CHART,
    dangling_route_backends,
    images,
    images_outside_registry,
    render,
)

# A sentinel standing in for the per-env ECR registry. Anything not under it in a
# render is an image that would be pulled from the public internet.
_MIRROR = "mirror.invalid/fangorn-test"

_AWS_ENV_SETS = {
    "global.imageRegistry": _MIRROR,
    "global.pythonRepository": f"{_MIRROR}/python",
    "global.pythonImageTag": "t",
    "global.predictorRepository": f"{_MIRROR}/predictor",
    "global.predictorImageTag": "t",
    "global.uiRepository": f"{_MIRROR}/ui",
    "global.uiImageTag": "t",
    "objectStorage.bucket": "b",
}


class TestNoImageEscapesTheMirror:
    """Property 1: with a private registry set, every image resolves to it.

    Charts that carry their own image defaults — cert-manager, external-secrets,
    external-dns, metrics-server — resolve to quay.io / ghcr.io / registry.k8s.io
    unless redirected, so the sweep covers every rendered image rather than a
    list of the ones already known to need it.
    """

    @pytest.mark.parametrize("env", ["integ", "review", "template"])
    def test_platform_chart(self, env: str) -> None:
        overlay = CLUSTERS_DIR / env / "values.yaml"
        if not overlay.exists():
            pytest.skip(f"no overlay for {env}")
        docs = render(CHART_PATH, [COMPONENTS_FILE, overlay], _AWS_ENV_SETS)
        escaped = images_outside_registry(docs, _MIRROR)
        assert not escaped, (
            f"{env}: {len(escaped)} image(s) resolve outside the configured "
            f"registry, so an air-gapped install cannot pull them: {escaped}"
        )

    def test_gateway_data_plane_is_covered_too(self) -> None:
        """The EnvoyProxy CR's image is a real image reference — count it.

        It lives under a CR spec rather than a PodSpec, so a sweep that only
        walks PodSpecs misses it while the control plane looks correctly mirrored.
        """
        docs = render(
            GATEWAY_CHART,
            [GATEWAY_CHART / "values.yaml", COMPONENTS_FILE],
            {"envoyProxy.image": f"{_MIRROR}/envoyproxy/envoy:v1"},
        )
        assert f"{_MIRROR}/envoyproxy/envoy:v1" in images(docs), (
            "the EnvoyProxy CR's container.image is not reachable by an "
            "image sweep — a data-plane escape would go unnoticed"
        )


class TestEveryRouteHasABackend:
    """Property 2: an HTTPRoute must have a Service behind it.

    The gateway and platform charts are fed separate values files. When they
    disagree about which servers exist, the gateway happily routes to Services
    that were never created and every request 500s — while the load balancer and
    its target group both report healthy, so nothing looks wrong.
    """

    @pytest.mark.parametrize(
        ("env", "gateway_values"),
        [
            # review and template both ship a cluster overlay AND a static gateway
            # values file, so both cases really run. integ's is a .tpl needing SSM
            # substitution and is skipped below — keep it listed so it starts
            # being checked if it ever becomes static.
            ("review", "values-review.yaml"),
            ("template", "values-template.yaml"),
            ("integ", "values-integ.yaml.tpl"),
        ],
    )
    def test_routes_match_services(self, env: str, gateway_values: str) -> None:
        overlay = CLUSTERS_DIR / env / "values.yaml"
        gw_values = GATEWAY_CHART / gateway_values
        if not overlay.exists() or not gw_values.exists():
            pytest.skip(f"{env}: overlay or gateway values missing")
        if gw_values.suffix == ".tpl":
            pytest.skip(f"{env}: needs envsubst of SSM values; covered by {env} deploy")

        platform = render(CHART_PATH, [COMPONENTS_FILE, overlay], _AWS_ENV_SETS)
        gateway = render(
            GATEWAY_CHART,
            [GATEWAY_CHART / "values.yaml", gw_values, COMPONENTS_FILE],
        )
        dangling = dangling_route_backends(gateway, platform)
        assert not dangling, (
            f"{env}: HTTPRoute(s) point at Services the platform chart never "
            f"creates, so each returns 500 while the load balancer reports "
            f"healthy: {dangling}"
        )

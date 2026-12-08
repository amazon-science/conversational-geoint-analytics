"""Gateway listener invariants for every edge shape, asserted as properties.

The defect these exist for: the 443 listener was gated on `gateway.hostname`, so
an environment that terminates TLS but has no DNS name of its own — an imported
certificate, or bring-your-own-DNS — rendered ONLY the plaintext gateway port and
could never be reached on 443. It looked healthy from every angle: the pods ran,
the Gateway programmed, and the missing listener was visible only by diffing the
rendered manifest against one from an environment that happened to have a
hostname. A workaround in the deploy script injected a hostname purely to make
the listener appear.

So these do not enumerate the environments that exist today. They enumerate the
edge SHAPES and assert one property of each:

  1. Every TLS-terminating shape has a 443 listener — hostname or not.
  2. A non-terminating shape has none, so local k3s stays HTTP-only.
  3. Envoy termination presents the configured secret and nothing else.
  4. Load-balancer termination references no in-cluster certificate at all.

Pure `helm template` renders: no cluster, no network.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from helm_test_helpers import HELM_ROOT, helm_template_chart

GATEWAY_CHART = HELM_ROOT / "gateway"

# The port every TLS-terminating edge listens on. Mirrors EDGE_TLS_PORT in
# aws/lib/config/edge.ts.
TLS_PORT = 443

# The chart's default plaintext port. Mirrors EDGE_PLAINTEXT_PORT in edge.ts,
# which is what the deployment config reports as the port of a `tls: none` edge —
# test_plaintext_port_matches_the_edge_contract pins the two together.
PLAINTEXT_PORT = 3000

SECRET_NAME = "fangorn-edge-tls"  # pragma: allowlist secret


@dataclass(frozen=True)
class EdgeShape:
    """One deployable edge shape, named as an operator would describe it."""

    name: str
    terminates_tls: bool
    values: dict[str, str] = field(default_factory=dict)


# Every shape the platform supports. A new one is added HERE and is then covered
# by every property below, rather than needing a new test.
SHAPES = [
    EdgeShape(
        name="local k3s: no TLS, ClusterIP",
        terminates_tls=False,
        values={"envoyService.type": "ClusterIP"},
    ),
    EdgeShape(
        name="review: no TLS, load balancer, no hostname",
        terminates_tls=False,
        values={"envoyService.type": "LoadBalancer"},
    ),
    EdgeShape(
        name="integ: load balancer terminates, with hostname",
        terminates_tls=True,
        values={
            "envoyService.type": "LoadBalancer",
            "gateway.hostname": "fangorn.example.com",
            "gateway.tlsTermination": "nlb",
        },
    ),
    EdgeShape(
        # The shape that could not reach 443 before: an imported certificate on
        # the load balancer and no DNS name of this deployment's own.
        name="imported certificate, NO hostname",
        terminates_tls=True,
        values={
            "envoyService.type": "LoadBalancer",
            "gateway.tlsTermination": "nlb",
        },
    ),
    EdgeShape(
        name="Envoy terminates, with hostname",
        terminates_tls=True,
        values={
            "envoyService.type": "LoadBalancer",
            "gateway.hostname": "fangorn.example.com",
            "gateway.tlsTermination": "envoy",
            "gateway.tlsSecretName": SECRET_NAME,
        },
    ),
    EdgeShape(
        # The air-gapped / bring-your-own-DNS posture: in-cluster key material and
        # no hostname anywhere.
        name="Envoy terminates, NO hostname",
        terminates_tls=True,
        values={
            "envoyService.type": "LoadBalancer",
            "gateway.tlsTermination": "envoy",
            "gateway.tlsSecretName": SECRET_NAME,
        },
    ),
]

TERMINATING = [s for s in SHAPES if s.terminates_tls]
NON_TERMINATING = [s for s in SHAPES if not s.terminates_tls]


def _gateway(shape: EdgeShape) -> dict:
    manifests = helm_template_chart(GATEWAY_CHART, **shape.values)
    for doc in manifests:
        if doc.get("kind") == "Gateway":
            return doc
    raise AssertionError(f"{shape.name}: no Gateway resource rendered")


def _listeners(shape: EdgeShape) -> list[dict]:
    return _gateway(shape)["spec"]["listeners"]


def _listener(shape: EdgeShape, name: str) -> dict | None:
    return next((li for li in _listeners(shape) if li["name"] == name), None)


def _ids(shapes: list[EdgeShape]) -> list[str]:
    return [s.name for s in shapes]


class TestEveryTerminatingEdgeIsOn443:
    """Property 1 — the bug. No shape may terminate TLS off 443."""

    @pytest.mark.parametrize("shape", TERMINATING, ids=_ids(TERMINATING))
    def test_has_a_443_listener(self, shape: EdgeShape):
        listener = _listener(shape, "https")
        assert listener is not None, (
            f"{shape.name}: terminates TLS but rendered no 443 listener. "
            "The listener must not be gated on knowing a hostname."
        )
        assert listener["port"] == TLS_PORT

    @pytest.mark.parametrize("shape", TERMINATING, ids=_ids(TERMINATING))
    def test_443_does_not_require_a_hostname(self, shape: EdgeShape):
        # The listener may carry a hostname when one is configured, but its
        # EXISTENCE may not depend on that. Asserted per shape so the hostname-less
        # cases prove the point rather than being skipped.
        listener = _listener(shape, "https")
        assert listener is not None
        if not shape.values.get("gateway.hostname"):
            assert "hostname" not in listener


class TestNonTerminatingEdgesAreUnchanged:
    """Property 2 — local dev and review must render exactly as before."""

    @pytest.mark.parametrize("shape", NON_TERMINATING, ids=_ids(NON_TERMINATING))
    def test_no_443_listener(self, shape: EdgeShape):
        assert _listener(shape, "https") is None, (
            f"{shape.name}: does not terminate TLS but rendered a 443 listener"
        )

    @pytest.mark.parametrize("shape", NON_TERMINATING, ids=_ids(NON_TERMINATING))
    def test_serves_the_plaintext_port(self, shape: EdgeShape):
        listener = _listener(shape, "http")
        assert listener is not None
        assert listener["protocol"] == "HTTP"
        assert listener["port"] == PLAINTEXT_PORT

    @pytest.mark.parametrize("shape", NON_TERMINATING, ids=_ids(NON_TERMINATING))
    def test_references_no_certificate(self, shape: EdgeShape):
        for listener in _listeners(shape):
            assert "tls" not in listener, (
                f"{shape.name}: a non-TLS edge referenced certificate material"
            )

    def test_local_default_needs_no_tls_configuration(self):
        # The chart default must be the no-TLS shape: local dev passes no TLS
        # values at all, and a `nlb` default would render a 443 listener there.
        listeners = _listeners(EdgeShape("chart defaults", False))
        assert [li["name"] for li in listeners] == ["http"]


class TestEnvoyTermination:
    """Property 3 — Envoy presents the configured secret, and only that."""

    ENVOY = [
        s for s in TERMINATING if s.values.get("gateway.tlsTermination") == "envoy"
    ]

    @pytest.mark.parametrize("shape", ENVOY, ids=_ids(ENVOY))
    def test_terminates_with_the_configured_secret(self, shape: EdgeShape):
        listener = _listener(shape, "https")
        assert listener is not None
        assert listener["protocol"] == "HTTPS"
        assert listener["tls"]["mode"] == "Terminate"
        assert listener["tls"]["certificateRefs"] == [
            {"kind": "Secret", "name": SECRET_NAME}
        ]

    def test_render_fails_without_a_secret_name(self):
        # A missing secret must fail the render, not produce a listener with
        # nothing to present. This is the chart-level backstop; the deploy script
        # and preflight both catch it earlier with a fuller message.
        with pytest.raises(AssertionError, match="tlsSecretName is required"):
            helm_template_chart(
                GATEWAY_CHART,
                **{
                    "envoyService.type": "LoadBalancer",
                    "gateway.tlsTermination": "envoy",
                },
            )


class TestLoadBalancerTermination:
    """Property 4 — nothing in the cluster holds the certificate."""

    NLB = [s for s in TERMINATING if s.values.get("gateway.tlsTermination") == "nlb"]

    @pytest.mark.parametrize("shape", NLB, ids=_ids(NLB))
    def test_443_is_plain_http(self, shape: EdgeShape):
        # The load balancer has already decrypted, so the listener behind it
        # speaks HTTP. An HTTPS listener here would refuse every request.
        listener = _listener(shape, "https")
        assert listener is not None
        assert listener["protocol"] == "HTTP"
        assert listener["port"] == TLS_PORT

    @pytest.mark.parametrize("shape", NLB, ids=_ids(NLB))
    def test_no_in_cluster_certificate_reference(self, shape: EdgeShape):
        # The key lives on the load balancer. A certificateRef here would mean a
        # copy of it in the cluster too.
        for listener in _listeners(shape):
            assert "tls" not in listener, (
                f"{shape.name}: load-balancer termination referenced an "
                "in-cluster certificate"
            )


class TestListenerCoherence:
    """Invariants the Gateway API itself enforces, caught at render instead."""

    @pytest.mark.parametrize("shape", SHAPES, ids=_ids(SHAPES))
    def test_no_two_hostnameless_listeners_share_a_port(self, shape: EdgeShape):
        # Two listeners on one port with no hostname is a HostnameConflict: the
        # Gateway never programs. This is why the health listener is gated on a
        # hostname being set — without one, `http` already matches everything.
        seen: set[int] = set()
        for listener in _listeners(shape):
            if "hostname" in listener:
                continue
            port = listener["port"]
            assert port not in seen, (
                f"{shape.name}: two listeners with no hostname on port {port} — "
                "the Gateway would report HostnameConflict"
            )
            seen.add(port)

    @pytest.mark.parametrize("shape", SHAPES, ids=_ids(SHAPES))
    def test_listener_names_are_unique(self, shape: EdgeShape):
        names = [li["name"] for li in _listeners(shape)]
        assert len(names) == len(set(names)), f"{shape.name}: duplicate listeners"

    @pytest.mark.parametrize("shape", SHAPES, ids=_ids(SHAPES))
    def test_every_route_targets_a_listener_that_exists(self, shape: EdgeShape):
        """A route whose sectionName names an unrendered listener sits NoMatchingParent forever.

        The health listener (gateway.yaml) and its httproutes.yaml route are gated
        on the same predicate by comment only; this pins the pairing over every
        shape without needing to know which predicate is which.
        """
        names = {li["name"] for li in _listeners(shape)}
        for doc in helm_template_chart(GATEWAY_CHART, **shape.values):
            if doc.get("kind") != "HTTPRoute":
                continue
            for ref in doc.get("spec", {}).get("parentRefs", []):
                section = ref.get("sectionName")
                if section is not None:
                    assert section in names, (
                        f"{shape.name}: {doc['metadata']['name']} targets listener "
                        f"'{section}', which this shape does not render"
                    )

    def test_plaintext_port_matches_the_edge_contract(self):
        # The deployment config reports PLAINTEXT_PORT as the port of a
        # `tls: none` edge (EDGE_PLAINTEXT_PORT in edge.ts). If the chart default
        # moved, preflight would report a port the gateway does not serve.
        edge_ts = (HELM_ROOT.parent / "aws" / "lib" / "config" / "edge.ts").read_text()
        assert f"EDGE_PLAINTEXT_PORT = {PLAINTEXT_PORT}" in edge_ts
        assert f"EDGE_TLS_PORT = {TLS_PORT}" in edge_ts
        default_port = _listener(EdgeShape("chart defaults", False), "http")
        assert default_port is not None
        assert default_port["port"] == PLAINTEXT_PORT


def test_shipped_terminating_env_declares_its_termination():
    # A `helm upgrade` outside the deploy script reads only the values file. If a
    # terminating environment does not state its termination there, it falls back
    # to the chart default (none) and silently drops its 443 listener. So the
    # shipped terminating env declares it, matching the edge contract the deploy
    # applies via --set.
    integ_values = (GATEWAY_CHART / "values-integ.yaml.tpl").read_text()
    assert "tlsTermination: nlb" in integ_values

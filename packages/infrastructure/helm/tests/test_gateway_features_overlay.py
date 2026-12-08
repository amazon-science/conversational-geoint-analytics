"""The gateway chart must see the same deployment profile as the platform chart.

``config/components.yaml`` holds the global feature defaults (mlops and streaming
OFF); an environment opts a subsystem back on in ``clusters/<env>/values.yaml``,
and both charts take it from there. When the gateway deploy did not read that
file, the two releases disagreed about the same environment: the platform
deployed the mlops services and the gateway rendered no routes for them.

Nothing about that failure is visible. Every pod is Ready, and a request to the
unrouted prefix falls through to the UI catch-all, which answers **307** rather
than 404 — so a healthy MLflow reads as an unhealthy service.

Both cases below render through ``render_invariants.render_gateway``, the same
composition ``helm-deploy-gateway.sh`` performs and ``_preflight.sh`` asserts, so
a test here cannot pass against a composition that no longer ships.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from helm_test_helpers import AWS_ENV_VALUES_FILES
from render_invariants import (
    CLUSTERS_DIR,
    COMPONENTS_FILE,
    DIRECT_ROOTS_ROUTES_ON,
    GATEWAY_CHART,
    features_block,
    render,
    render_gateway,
)

# Routes the gateway renders only when the mlops feature is on, and which the
# integration suite probes by name.
MLOPS_ROUTES = frozenset({"fangorn-mlflow"})
# The mlops roots servers' direct routes, which also need roots.exposeDirectRoutes.
MLOPS_DIRECT_ROUTES = frozenset({
    "fangorn-roots-mlops-training",
    "fangorn-roots-mlops-kserve",
    "fangorn-roots-mlops-capabilities",
})

AWS_SPECS = sorted(AWS_ENV_VALUES_FILES)


def _cluster_values(spec: str) -> Path:
    return CLUSTERS_DIR / spec / "values.yaml"


def _declared_profile(spec: str) -> dict:
    """`spec`'s `features` map, read with a real YAML parser.

    Deliberately NOT read through `features_block`. That is the parser the deploy
    uses and the one these assertions exist to protect, so an oracle derived from
    it would turn a header shape it drops into an environment that merely looks
    like it never opted in — a skip instead of a failure.
    """
    document = yaml.safe_load(_cluster_values(spec).read_text()) or {}
    return document.get("features") or {}


def _mlops_enabled(spec: str) -> bool:
    return bool((_declared_profile(spec).get("mlops") or {}).get("enabled"))


def _route_names(manifests: list[dict]) -> set[str]:
    return {
        doc["metadata"]["name"] for doc in manifests if doc.get("kind") == "HTTPRoute"
    }


class TestTheProfileReachesTheGateway:
    @pytest.mark.parametrize("spec", AWS_SPECS)
    def test_an_env_that_enables_mlops_gets_its_routes(self, spec: str) -> None:
        if not _mlops_enabled(spec):
            pytest.skip(f"{spec}: its overlay does not enable mlops")

        rendered = _route_names(render_gateway(spec))
        direct = _route_names(render_gateway(spec, DIRECT_ROOTS_ROUTES_ON))
        missing = (MLOPS_ROUTES - rendered) | (MLOPS_DIRECT_ROUTES - direct)

        assert not missing, (
            f"{spec} enables the mlops feature but the gateway rendered no route "
            f"for {sorted(missing)}. The platform chart deploys these services, so "
            f"unrouted traffic falls through to the UI catch-all and answers 307 "
            f"instead of reaching them."
        )

    @pytest.mark.parametrize("spec", AWS_SPECS)
    def test_the_extracted_block_carries_the_whole_declaration(self, spec: str) -> None:
        """`features_block` must not lose what a YAML parser can see.

        It is an awk line matcher, so a header it does not recognise — a trailing
        comment, or flow style — yields nothing and the deploy falls back to the
        global defaults with the routes gone. Holding it to the file's real YAML is
        what makes that a failure rather than an environment that reads as never
        having opted in.
        """
        extracted = yaml.safe_load(features_block(_cluster_values(spec))) or {}

        assert (extracted.get("features") or {}) == _declared_profile(spec), (
            f"features_block lost part of {spec}'s profile. The deploy hands this "
            f"block to the gateway chart, so whatever it drops silently reverts to "
            f"the config/components.yaml defaults."
        )

    def test_at_least_one_environment_enables_mlops(self) -> None:
        """Non-vacuity: every case above skipping is a silent loss of the gate."""
        enabled = [spec for spec in AWS_SPECS if _mlops_enabled(spec)]
        assert enabled, (
            f"no environment in {AWS_SPECS} enables mlops, so the parity assertion "
            f"skipped every case and proves nothing"
        )

    def test_no_gateway_values_file_declares_the_profile(self) -> None:
        """A property, not a list: any NEW values file is covered for free.

        The deploy layers the profile last, so a copy here is outranked rather than
        honoured — and the two can then disagree silently. Keeping the declaration
        out of these files leaves one place it can be set.
        """
        offenders = [
            path.name
            for path in sorted(GATEWAY_CHART.glob("values-*.yaml*"))
            if (yaml.safe_load(path.read_text()) or {}).get("features")
        ]
        assert not offenders, (
            f"these gateway values files declare their own `features` profile: "
            f"{offenders}. It belongs to clusters/<env>/values.yaml, which both "
            f"charts read — a second copy drifts from the platform's."
        )

    def test_without_the_profile_the_global_default_wins(self) -> None:
        """Pins the mechanism, so the fix cannot be quietly reverted.

        components.yaml turns mlops OFF, and `mlops.enabled` alone must not bring
        the routes back — otherwise the profile is not what the overlay overrides
        and the parity assertion above proves nothing either.
        """
        docs = render(
            GATEWAY_CHART,
            [GATEWAY_CHART / "values.yaml", COMPONENTS_FILE],
            {"mlops.enabled": "true", **DIRECT_ROOTS_ROUTES_ON},
            namespace="fangorn-gateway",
            release="fangorn-gateway",
        )

        assert not ((MLOPS_ROUTES | MLOPS_DIRECT_ROUTES) & _route_names(docs)), (
            "components.yaml disables mlops, so the gateway must render no mlops "
            "routes without the per-environment profile"
        )

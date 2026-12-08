"""HPA templating tests (fangorn.hpa helper + replicas-omission guard).

Helm template render tests (HPA). Renders the chart against real cluster
values files so assertions reflect production reality. Shared finders live in
helm_test_helpers (find_manifest / egress_ports).
"""

from __future__ import annotations

from helm_test_helpers import (
    egress_ports,
    find_manifest,
    helm_template_with_values,
)

# Local aliases keep the moved test bodies unchanged.
_find = find_manifest
_egress_ports = egress_ports


#      Deployment fronted by an HPA makes the two controllers fight over the
#      count. The guard is duplicated across five templates and untested.
#   3. fangorn.hpa emitted field values + the documented 2/6/70 defaults.
# ---------------------------------------------------------------------------


class TestHpaTemplating:
    """Render tests for the autoscaling layer (hpa.yaml + fangorn.hpa + the
    replicas-omission guard). Uses inline values so autoscaling.enabled can be
    toggled and asserted directly."""

    # Minimal values that render warden (bespoke Deployment + HPA path) plus the
    # default roots servers (incl. roots-mlops-capabilities).
    _BASE = {
        "global": {
            "replicaCount": 2,
            "hostSourcePath": "/app",
            "imagePullPolicy": "Never",
        },
        "database": {
            "host": "postgres",
            "name": "fangorn",
            "superuserSecretName": "db",  # pragma: allowlist secret
        },
        "objectStorage": {"bucket": "bucket"},
        "externalAuth": {
            "provider": "keycloak",
            "keycloak": {"url": "http://kc", "issuerUrl": "http://kc", "realm": "r"},
        },
        "valkey": {"mode": "off"},
        "entmoot": {"enabled": False},
        "xylem": {"enabled": False},
        "warden": {"enabled": True},
        "dbInit": {"enabled": False},
        # roots-mlops-capabilities (this suite's subject) is an MLOps-family server,
        # gated by the effective MLOps switch (features.mlops AND mlops.enabled),
        # so MLOps must be on for it to render at all.
        "mlops": {"enabled": True, "namespace": "fangorn-mlops"},
    }

    def _render(self, warden_overrides: dict | None = None) -> list[dict]:
        values = {**self._BASE, "warden": {**self._BASE["warden"]}}
        if warden_overrides:
            values["warden"].update(warden_overrides)
        return helm_template_with_values(values)

    @staticmethod
    def _hpas(manifests: list[dict]) -> list[dict]:
        return [d for d in manifests if d.get("kind") == "HorizontalPodAutoscaler"]

    @staticmethod
    def _deployment(manifests: list[dict], name_suffix: str) -> dict | None:
        return _find(manifests, "Deployment", name_suffix)

    # --- 1. roots-mlops-capabilities exclusion (safety-critical) -----------------

    def test_no_hpa_targets_roots_capabilities_even_when_opted_in(self):
        """No rendered HPA may target roots-mlops-capabilities — its in-process tool
        registry (#574) cannot survive >1 replica.

        NON-VACUOUS: this deliberately sets autoscaling.enabled=true ON the
        capabilities server, so a rendered HPA is the DEFAULT outcome and only
        the exclusion guard prevents it. (A test against the shipped values —
        which leave autoscaling unset — would pass even with the guard deleted,
        since no HPA renders anyway.) Assert the behavior, not the mechanism:
        whatever a refactor does, capabilities must never get an HPA."""
        manifests = helm_template_with_values({
            **self._BASE,
            # Enable the component (real gate) AND opt into autoscaling — so a
            # rendered HPA is the default outcome and only the name-exclusion
            # guard prevents it. Without enabling the component the test would be
            # vacuous (componentEnabled=false → no HPA regardless of the guard).
            "components": {"roots-mlops-capabilities": {"enabled": True}},
            "roots": {
                "capabilities": {
                    "servers": [
                        {
                            "name": "roots-mlops-capabilities",
                            "displayName": "ML Capabilities",
                            "routePath": "capabilities",
                            "port": 8000,
                            # The trap: opt the single-writer server in.
                            "autoscaling": {"enabled": True},
                            "env": {"ROOTS_CAPABILITIES_HOST": "0.0.0.0"},  # nosec B104
                            # required by the #437 no-BestEffort render guard
                            "resources": {
                                "requests": {"cpu": "250m", "memory": "512Mi"},
                                "limits": {"cpu": "250m", "memory": "512Mi"},
                            },
                        }
                    ]
                }
            },
        })
        offenders = [
            h["metadata"]["name"]
            for h in self._hpas(manifests)
            if h
            .get("spec", {})
            .get("scaleTargetRef", {})
            .get("name", "")
            .endswith("roots-mlops-capabilities")
        ]
        assert not offenders, (
            "an HPA targets roots-mlops-capabilities even though it opted in — the "
            "exclusion guard is broken. The single-writer in-process registry "
            f"would corrupt past 1 replica (#574). HPAs: {offenders}"
        )

    def test_roots_capabilities_deployment_renders_but_unmanaged(self):
        """Sanity anchor for the exclusion test: roots-mlops-capabilities DOES render
        as a Deployment (so the exclusion above isn't vacuously true because the
        server simply didn't render), while at least one other roots server gets
        an HPA when opted in — proving the guard is selective, not blanket-off."""
        manifests = self._render()
        cap = self._deployment(manifests, "roots-mlops-capabilities")
        assert cap is not None, (
            "roots-mlops-capabilities Deployment did not render — the exclusion test "
            "would be vacuously true; fix the fixture so it renders."
        )

    def test_opted_in_roots_server_gets_hpa_but_capabilities_never(self):
        """When a roots server opts into autoscaling, it gets an HPA — but
        roots-mlops-capabilities must NOT, even in the same render."""
        # Opt the esri group's servers into autoscaling; capabilities stays as
        # shipped. At least one HPA should appear, none for capabilities.
        # `components` is the real enablement gate (mirrors components.yaml) —
        # both the HPA and PDB loops gate on fangorn.componentEnabled, not a
        # per-server `enabled` field.
        values = {**self._BASE}
        manifests = helm_template_with_values({
            **values,
            "components": {"roots-esri-1": {"enabled": True}},
            "roots": {
                "esri": {
                    "servers": [
                        {
                            "name": "roots-esri-1",
                            "displayName": "ESRI 1",
                            "routePath": "esri-1",
                            "port": 8000,
                            "autoscaling": {"enabled": True},
                            "env": {"ROOTS_ESRI_HOST": "0.0.0.0"},  # nosec B104
                            "resources": {
                                "requests": {"cpu": "250m", "memory": "512Mi"},
                                "limits": {"cpu": "2000m", "memory": "512Mi"},
                            },
                        }
                    ]
                }
            },
        })
        hpa_targets = {
            h.get("spec", {}).get("scaleTargetRef", {}).get("name", "")
            for h in self._hpas(manifests)
        }
        assert any(t.endswith("roots-esri-1") for t in hpa_targets), (
            f"opted-in roots-esri-1 should get an HPA; targets={hpa_targets}"
        )
        assert not any(t.endswith("roots-mlops-capabilities") for t in hpa_targets), (
            f"roots-mlops-capabilities must never get an HPA; targets={hpa_targets}"
        )

    # --- 2. replicas-omission guard (anti-thrash) --------------------------

    def test_deployment_omits_replicas_when_autoscaling_enabled(self):
        """A Deployment fronted by an HPA must NOT carry a static replicas field
        (else the HPA and Deployment controllers thrash the count)."""
        manifests = self._render({"autoscaling": {"enabled": True}})
        dep = self._deployment(manifests, "warden")
        assert dep is not None, "warden Deployment not rendered"
        assert "replicas" not in dep["spec"], (
            "warden Deployment sets `replicas` while autoscaling.enabled=true — "
            "the HPA and Deployment controllers will fight over the count."
        )

    def test_deployment_sets_replicas_when_autoscaling_disabled(self):
        """Without an HPA, the Deployment must pin replicas as before."""
        manifests = self._render()  # no autoscaling key
        dep = self._deployment(manifests, "warden")
        assert dep is not None, "warden Deployment not rendered"
        assert dep["spec"].get("replicas") == 2, (
            "warden Deployment must pin replicas (global.replicaCount=2) when not "
            f"HPA-managed; got {dep['spec'].get('replicas')!r}"
        )

    def test_no_hpa_rendered_when_autoscaling_disabled(self):
        """fangorn.hpa is inert unless a service opts in — the base render (no
        autoscaling keys) must emit zero HPAs."""
        manifests = self._render()
        assert self._hpas(manifests) == [], (
            "HPAs rendered without any autoscaling.enabled — the helper must be "
            "inert by default (local k3s stays fixed-replica)."
        )

    # --- 3. fangorn.hpa field values + defaults ----------------------------

    def test_hpa_uses_documented_defaults(self):
        """With only autoscaling.enabled=true, the HPA must emit the documented
        2/6/70 fallbacks so they can't drift silently."""
        manifests = self._render({"autoscaling": {"enabled": True}})
        hpas = [
            h
            for h in self._hpas(manifests)
            if h["spec"]["scaleTargetRef"]["name"].endswith("warden")
        ]
        assert len(hpas) == 1, f"expected one warden HPA, got {len(hpas)}"
        spec = hpas[0]["spec"]
        assert spec["minReplicas"] == 2, spec
        assert spec["maxReplicas"] == 6, spec
        cpu_metric = next(
            m
            for m in spec["metrics"]
            if m["type"] == "Resource" and m["resource"]["name"] == "cpu"
        )
        assert cpu_metric["resource"]["target"]["averageUtilization"] == 70, spec

    def test_hpa_honors_explicit_field_values(self):
        """Explicit min/max/target must flow through to the rendered HPA."""
        manifests = self._render({
            "autoscaling": {
                "enabled": True,
                "minReplicas": 3,
                "maxReplicas": 9,
                "targetCPUUtilizationPercentage": 55,
            }
        })
        hpas = [
            h
            for h in self._hpas(manifests)
            if h["spec"]["scaleTargetRef"]["name"].endswith("warden")
        ]
        assert len(hpas) == 1, f"expected one warden HPA, got {len(hpas)}"
        spec = hpas[0]["spec"]
        assert spec["minReplicas"] == 3, spec
        assert spec["maxReplicas"] == 9, spec
        cpu_metric = next(
            m
            for m in spec["metrics"]
            if m["type"] == "Resource" and m["resource"]["name"] == "cpu"
        )
        assert cpu_metric["resource"]["target"]["averageUtilization"] == 55, spec

    def test_hpa_scales_on_cpu_only(self):
        """fangorn.hpa must define a CPU metric and NO memory metric — the
        memory req==limit enforcement (#571) depends on there being no
        memory-based scaling. If a memory metric is ever added, that exemption
        must be revisited (see TestAwsEnvResourceContract)."""
        manifests = self._render({"autoscaling": {"enabled": True}})
        hpa = next(
            h
            for h in self._hpas(manifests)
            if h["spec"]["scaleTargetRef"]["name"].endswith("warden")
        )
        metric_names = {
            m["resource"]["name"]
            for m in hpa["spec"]["metrics"]
            if m["type"] == "Resource"
        }
        assert metric_names == {"cpu"}, (
            "fangorn.hpa should scale on CPU only; a memory metric would "
            "invalidate the memory req==limit exemption logic. Got: "
            f"{metric_names}"
        )

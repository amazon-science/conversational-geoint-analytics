"""NetworkPolicies an EKS cluster actually enforces.

EKS Auto Mode stores every NetworkPolicy and enforces none of them until the VPC
CNI's policy controller is switched on (``amazon-vpc-cni`` in ``kube-system``,
``enable-network-policy-controller: "true"``). An overlay declares enforcement
in ``network-policy.yaml``, which ``helm-deploy-fangorn.sh`` applies after the
platform's ``helm upgrade``. ``render_invariants`` (CI and preflight both) fails
an EKS overlay that renders policies without it, and any overlay that declares
it in a file applied before Helm.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_network_policy_enforcement.py
"""

from __future__ import annotations

import pytest
import render_invariants
from helm_test_helpers import CLUSTERS_DIR
from render_invariants import (
    ENFORCEMENT_PENDING,
    PRE_HELM_OVERLAY_FILES,
    SELF_ENFORCING_OVERLAYS,
    check_environment,
    network_policy_enforced,
    pre_helm_enforcement_files,
)

_CONTROLLER_ON = (
    "apiVersion: v1\nkind: ConfigMap\n"
    "metadata: {name: amazon-vpc-cni, namespace: kube-system}\n"
    'data: {enable-network-policy-controller: "true"}\n'
)

OVERLAYS = sorted(
    path.name for path in CLUSTERS_DIR.iterdir() if (path / "values.yaml").exists()
)

EKS_OVERLAYS = sorted(
    path.name
    for path in CLUSTERS_DIR.iterdir()
    if (path / "infrastructure.yaml").exists()
    and path.name not in SELF_ENFORCING_OVERLAYS
)


class TestEveryEksOverlay:
    @pytest.mark.parametrize("env", EKS_OVERLAYS)
    def test_enforces_its_policies_or_is_a_named_pending_rollout(self, env: str):
        assert network_policy_enforced(env) or env in ENFORCEMENT_PENDING

    @pytest.mark.parametrize("env", sorted(ENFORCEMENT_PENDING))
    def test_a_pending_rollout_is_one_that_has_not_landed(self, env: str):
        """An overlay that turned enforcement on leaves the pending list."""
        assert not network_policy_enforced(env)

    def test_review_integ_and_new_environments_enforce(self):
        assert network_policy_enforced("review")
        assert network_policy_enforced("integ")
        assert network_policy_enforced("template")


class TestEnforcementStartsAfterHelm:
    @pytest.mark.parametrize("env", OVERLAYS)
    def test_no_file_applied_before_helm_turns_it_on(self, env: str):
        assert pre_helm_enforcement_files(env) == []

    @pytest.mark.parametrize("early", PRE_HELM_OVERLAY_FILES)
    def test_an_overlay_that_turns_it_on_before_helm_fails(
        self, early, tmp_path, monkeypatch, capsys
    ):
        overlay = tmp_path / "review"
        overlay.mkdir()
        for path in (CLUSTERS_DIR / "review").iterdir():
            (overlay / path.name).write_text(path.read_text())
        body = (overlay / early).read_text()
        (overlay / early).write_text(f"{body}\n---\n{_CONTROLLER_ON}")
        monkeypatch.setattr(render_invariants, "CLUSTERS_DIR", tmp_path)
        assert pre_helm_enforcement_files("review") == [early]
        assert check_environment("review") != 0
        assert "applied before helm upgrade" in capsys.readouterr().err


class TestTheInvariant:
    def test_an_enforcing_overlay_passes(self, capsys):
        assert check_environment("review") == 0
        assert "the cluster enforces the" in capsys.readouterr().out

    def test_an_overlay_without_the_controller_fails(self, monkeypatch, capsys):
        monkeypatch.setattr(
            render_invariants, "network_policy_enforced", lambda _: False
        )
        assert check_environment("review") != 0
        err = capsys.readouterr().err
        assert "enforces none of them" in err
        assert "enable-network-policy-controller" in err

    def test_a_pending_rollout_warns_and_passes(self, monkeypatch, capsys):
        monkeypatch.setattr(
            render_invariants, "ENFORCEMENT_PENDING", frozenset({"review"})
        )
        monkeypatch.setattr(
            render_invariants, "network_policy_enforced", lambda _: False
        )
        assert check_environment("review") == 0
        assert "rollout pending" in capsys.readouterr().err

    def test_a_disabled_controller_is_not_enforcement(self, tmp_path, monkeypatch):
        overlay = tmp_path / "probe"
        overlay.mkdir()
        (overlay / "network-policy.yaml").write_text(
            _CONTROLLER_ON.replace('"true"', '"false"')
        )
        monkeypatch.setattr(render_invariants, "CLUSTERS_DIR", tmp_path)
        assert not network_policy_enforced("probe")

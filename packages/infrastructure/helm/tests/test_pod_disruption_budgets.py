"""PodDisruptionBudget coverage + do-not-disrupt removal.

Helm template render tests (PDB). Renders the chart against real cluster
values files so assertions reflect production reality. Shared finders live in
helm_test_helpers (find_manifest / egress_ports).
"""

from __future__ import annotations

import pytest
from helm_test_helpers import (
    egress_ports,
    find_manifest,
    render_aws_env,
)

# Local aliases keep the moved test bodies unchanged.
_find = find_manifest
_egress_ports = egress_ports


#      do-not-disrupt) has a PDB in a real AWS render.
#   2. No Deployment still carries do-not-disrupt (the annotation is gone).
#   3. Single-replica services get no PDB (maxUnavailable:1 there is pointless).
# ---------------------------------------------------------------------------


class TestPodDisruptionBudgets:
    """PDB coverage + do-not-disrupt removal, against a full AWS env render."""

    @pytest.fixture
    def docs(self):
        return render_aws_env("review")

    @staticmethod
    def _deployments_with_replicas(docs):
        """Map deployment name -> effective replica intent. HPA-managed
        Deployments omit `replicas`, so fold in the HPA's minReplicas."""
        hpa_min = {}
        for d in docs:
            if d.get("kind") == "HorizontalPodAutoscaler":
                ref = d["spec"]["scaleTargetRef"]
                hpa_min[ref["name"]] = d["spec"].get("minReplicas", 2)
        out = {}
        for d in docs:
            if d.get("kind") == "Deployment":
                n = d["metadata"]["name"]
                out[n] = hpa_min.get(n, d["spec"].get("replicas") or 1)
        return out

    @staticmethod
    def _pdb_names(docs):
        return {
            d["metadata"]["name"]
            for d in docs
            if d.get("kind") == "PodDisruptionBudget"
        }

    def test_every_multireplica_deployment_has_a_pdb(self, docs):
        """A node holding a multi-replica service must be drainable WITHOUT
        taking the service down — that requires a PDB bounding maxUnavailable."""
        pdbs = self._pdb_names(docs)
        gaps = [
            f"{name} ({replicas} replicas)"
            for name, replicas in self._deployments_with_replicas(docs).items()
            if int(replicas) > 1 and name not in pdbs
        ]
        assert not gaps, (
            "multi-replica Deployments without a PodDisruptionBudget — "
            "consolidation could evict all replicas at once:\n  - "
            + "\n  - ".join(gaps)
        )

    def test_no_deployment_carries_do_not_disrupt(self, docs):
        """karpenter.sh/do-not-disrupt pins a node forever and blocks
        consolidation — it must be gone from every long-lived Deployment (PDBs
        provide graceful protection instead)."""
        offenders = []
        for d in docs:
            if d.get("kind") in ("Deployment", "StatefulSet"):
                ann = (
                    d
                    .get("spec", {})
                    .get("template", {})
                    .get("metadata", {})
                    .get("annotations", {})
                    or {}
                )
                if ann.get("karpenter.sh/do-not-disrupt"):
                    offenders.append(d["metadata"]["name"])
        assert not offenders, (
            "Deployments still carry karpenter.sh/do-not-disrupt (pins the node, "
            f"blocks consolidation): {offenders}"
        )

    def test_pdb_uses_maxunavailable_one(self, docs):
        """Every PDB caps disru罪ption at one replica so consolidation drains
        gracefully rather than all-at-once."""
        bad = [
            d["metadata"]["name"]
            for d in docs
            if d.get("kind") == "PodDisruptionBudget"
            and d["spec"].get("maxUnavailable") != 1
        ]
        assert not bad, f"PDBs must set maxUnavailable: 1; offenders: {bad}"

    def test_single_replica_service_has_no_pdb(self, docs):
        """A PDB (maxUnavailable:1) on a 1-replica service is pointless — assert
        we don't emit one (e.g. roots-mlops-capabilities, which stays single-writer)."""
        pdbs = self._pdb_names(docs)
        singles = {
            name
            for name, replicas in self._deployments_with_replicas(docs).items()
            if int(replicas) == 1
        }
        # roots-mlops-capabilities is the canonical single-replica service (#574).
        overreach = [n for n in singles if n in pdbs]
        assert not overreach, (
            f"single-replica services should not get a PDB: {overreach}"
        )

    def test_mlops_role_can_create_predictor_pdbs(self, docs):
        """roots-mlops-training creates one PDB per multi-replica InferenceService."""
        role = _find(docs, "Role", "-mlops-training")
        assert role is not None
        assert any(
            "policy" in rule["apiGroups"]
            and "poddisruptionbudgets" in rule["resources"]
            and "create" in rule["verbs"]
            for rule in role["rules"]
        ), role["rules"]

"""The local Valkey is a valkey-operator ValkeyCluster (helm/fangorn-data).

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_fangorn_data_valkey.py

The chart (formerly fangorn-dev) used to run a hand-rolled valkey StatefulSet.
It now renders a ``valkey.io/v1alpha1`` ValkeyCluster, a ``<release>-valkey``
alias Service (the host of clusters/local/values.yaml's ``valkey.url``) and an
ingress-only NetworkPolicy. The operator owns ``app.kubernetes.io/component`` on its pods, so
the pods carry ``fangorn.io/component=valkey`` instead, and the fangorn chart's
egress policies for valkey.mode=off must select that label.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

_HELM = Path(__file__).resolve().parents[1]
_CHART = _HELM / "fangorn-data"
_FANGORN = _HELM / "fangorn"
_LOCAL_VALUES = _HELM.parent / "clusters" / "local" / "values.yaml"
_IMAGE = "docker.io/valkey/valkey:9.0.6-alpine"
_REQUIRED = (f"valkey.image={_IMAGE}", "postgresql.imageName=pg")


def _render(*set_args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["helm", "template", "fangorn-data", str(_CHART), "-n", "fangorn-platform"]
    for arg in set_args:
        cmd += ["--set", arg]
    return subprocess.run(  # nosec B603 B607
        cmd, capture_output=True, text=True, timeout=60
    )


def _docs(*set_args: str) -> list[dict]:
    result = _render(*set_args)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _one(docs: list[dict], kind: str, name: str | None = None) -> dict:
    found = [
        d
        for d in docs
        if d["kind"] == kind and (name is None or d["metadata"]["name"] == name)
    ]
    assert len(found) == 1, f"expected one {kind} {name or ''}, got {len(found)}"
    return found[0]


@pytest.fixture(scope="module")
def docs() -> list[dict]:
    return _docs(*_REQUIRED)


@pytest.fixture(scope="module")
def cluster(docs: list[dict]) -> dict:
    return _one(docs, "ValkeyCluster")


@pytest.fixture(scope="module")
def netpol(docs: list[dict]) -> dict:
    return _one(docs, "NetworkPolicy", "fangorn-data-valkey")


class TestTheImage:
    def test_image_comes_from_values(self, cluster):
        assert cluster["apiVersion"] == "valkey.io/v1alpha1"
        assert cluster["spec"]["image"] == _IMAGE

    @pytest.mark.parametrize(
        ("registry", "prefix"),
        [("", "docker.io"), ("registry.example.com/fangorn-acme",) * 2],
    )
    def test_without_an_image_it_is_the_pin_under_the_registry(self, registry, prefix):
        """A direct `helm install` from a bundle sets no image: the server is
        VALKEY_VERSION's copy (held by sync-derived-versions.py) under
        global.imageRegistry, where `install.sh --registry` pushed it."""
        pins = (_HELM.parent / "operator-versions.env").read_text()
        pin = next(
            line.split("=", 1)[1].split()[0]
            for line in pins.splitlines()
            if line.startswith("VALKEY_VERSION=")
        )
        sets = ["postgresql.imageName=pg"]
        sets += [f"global.imageRegistry={registry}"] if registry else []
        cluster = _one(_docs(*sets), "ValkeyCluster")
        assert cluster["spec"]["image"] == f"{prefix}/valkey/valkey:{pin}"

    def test_an_emptied_tag_still_fails_the_render(self):
        result = _render("postgresql.imageName=pg", "valkey.imageTag=")
        assert result.returncode != 0
        assert "valkey.imageTag is required" in result.stderr


@pytest.fixture(scope="module")
def fangorn_docs() -> list[dict]:
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(_FANGORN),
            "-f",
            str(_LOCAL_VALUES),
            "--set",
            "scriptScheduler.enabled=true",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


class TestTheValkeyCluster:
    def test_the_default_name(self, cluster):
        assert cluster["metadata"]["name"] == "fangorn-valkey"

    def test_its_name_comes_from_values_not_the_release(self):
        cluster = _one(_docs(*_REQUIRED, "valkey.clusterName=other"), "ValkeyCluster")
        assert cluster["metadata"]["name"] == "other"

    def test_a_name_over_41_characters_is_refused(self):
        """valkey-<name>-0-0 must fit the 52-character StatefulSet limit."""
        assert _render(*_REQUIRED, f"valkey.clusterName={'a' * 41}").returncode == 0
        result = _render(*_REQUIRED, f"valkey.clusterName={'a' * 42}")
        assert result.returncode != 0
        assert "at most 41" in result.stderr

    def test_one_shard_no_replicas_on_statefulsets(self, cluster):
        spec = cluster["spec"]
        assert (spec["shards"], spec["replicas"]) == (1, 0)
        assert spec["workloadType"] == "StatefulSet"

    def test_persistence_takes_the_cluster_default_storage_class(self, cluster):
        """storageClassName is immutable once set; k3s local-path is the default."""
        assert cluster["spec"]["persistence"] == {"size": "1Gi"}

    def test_persistence_size_follows_values(self):
        cluster = _one(
            _docs(*_REQUIRED, "valkey.persistence.size=3Gi"), "ValkeyCluster"
        )
        assert cluster["spec"]["persistence"]["size"] == "3Gi"

    def test_aof_persistence_as_before(self, cluster):
        assert cluster["spec"]["config"] == {
            "appendonly": "yes",
            "appendfsync": "everysec",
        }

    def test_resources_come_from_values(self, cluster):
        assert cluster["spec"]["resources"] == {
            "requests": {"memory": "64Mi", "cpu": "50m"},
            "limits": {"memory": "256Mi", "cpu": "250m"},
        }

    def test_no_exporter_image_to_pin_and_no_pdb(self, cluster):
        assert cluster["spec"]["exporter"] == {"enabled": False}
        assert cluster["spec"]["podDisruptionBudget"] == {"mode": "Disabled"}

    def test_the_pods_carry_a_label_the_operator_allows(self, cluster):
        labels = cluster["spec"]["podMetadata"]["labels"]
        assert labels == {"fangorn.io/component": "valkey"}
        # The operator rejects these keys under podMetadata at admission.
        reserved = {
            f"app.kubernetes.io/{k}"
            for k in ("name", "instance", "component", "part-of", "managed-by")
        }
        assert not [k for k in labels if k in reserved or k.startswith("valkey.io/")]

    def test_make_clean_keeps_the_cluster(self, cluster):
        """`helm uninstall` must not take the data (and its PVC) with it."""
        annotations = cluster["metadata"]["annotations"]
        assert annotations["helm.sh/resource-policy"] == "keep"


class TestTheDefaultUser:
    """Clients connect as Valkey's ``default`` user with no credentials.

    Entmoot (redis-py) and the UI carry no Valkey password. valkey-operator
    v0.9 manages ACL users through ``spec.acl.users`` and switches ``default``
    off when the spec does not declare it, so every client then fails with
    NOAUTH and entmoot crash-loops. The chart declares it, enabled and
    password-less, as the platform has always run it locally.
    """

    def test_the_default_user_is_declared(self, cluster):
        users = {u["name"]: u for u in cluster["spec"]["acl"]["users"]}
        assert "default" in users

    def test_it_is_enabled_without_a_password(self, cluster):
        default = {u["name"]: u for u in cluster["spec"]["acl"]["users"]}["default"]
        assert default["state"] == "Enabled"
        assert default["password"] == {"type": "Any"}

    def test_it_keeps_every_command_key_and_channel(self, cluster):
        default = {u["name"]: u for u in cluster["spec"]["acl"]["users"]}["default"]
        assert default["permissions"] == "+@all ~* &*"


class TestTheHandRolledValkeyIsGone:
    def test_no_statefulset(self, docs):
        assert not [d for d in docs if d["kind"] == "StatefulSet"]


class TestTheAliasService:
    def test_it_keeps_the_hostname_the_local_overlay_uses(self, docs):
        overlay = yaml.safe_load(_LOCAL_VALUES.read_text())
        assert overlay["valkey"]["url"] == "redis://fangorn-data-valkey:6379"
        service = _one(docs, "Service", "fangorn-data-valkey")
        assert service["spec"]["type"] == "ClusterIP"
        assert [(p["port"], p["targetPort"]) for p in service["spec"]["ports"]] == [
            (6379, 6379)
        ]

    def test_it_selects_the_operator_pod(self, docs):
        service = _one(docs, "Service", "fangorn-data-valkey")
        assert service["spec"]["selector"] == {"valkey.io/cluster": "fangorn-valkey"}

    def test_it_follows_the_cluster_name(self):
        service = _one(
            _docs(*_REQUIRED, "valkey.clusterName=x"), "Service", "fangorn-data-valkey"
        )
        assert service["spec"]["selector"] == {"valkey.io/cluster": "x"}


class TestTheNetworkPolicy:
    def test_it_selects_the_operator_pod(self, netpol):
        assert netpol["spec"]["podSelector"] == {
            "matchLabels": {"valkey.io/cluster": "fangorn-valkey"}
        }

    def test_ingress_only(self, netpol):
        assert netpol["spec"]["policyTypes"] == ["Ingress"]

    def test_the_clients_reach_the_client_port(self, netpol):
        rule = netpol["spec"]["ingress"][0]
        components = [
            peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
            for peer in rule["from"]
        ]
        assert components == ["entmoot", "entmoot-worker", "ui", "script-scheduler"]
        assert rule["ports"] == [{"protocol": "TCP", "port": 6379}]

    def test_the_operator_namespace_reaches_client_and_bus_ports(self, netpol):
        rule = netpol["spec"]["ingress"][1]
        assert rule["from"] == [
            {
                "namespaceSelector": {
                    "matchLabels": {
                        "kubernetes.io/metadata.name": "fangorn-infrastructure"
                    }
                }
            }
        ]
        assert rule["ports"] == [
            {"protocol": "TCP", "port": 6379},
            {"protocol": "TCP", "port": 16379},
        ]

    def test_nothing_else_is_let_in(self, netpol):
        assert len(netpol["spec"]["ingress"]) == 2


class TestTheFangornChartEgressReachesIt:
    """With valkey.mode=off (local) the worker and scheduler egress must select
    the label the ValkeyCluster's pods actually carry."""

    @pytest.mark.parametrize(
        "policy", ["fangorn-entmoot-worker", "fangorn-script-scheduler"]
    )
    def test_valkey_egress_selects_the_operator_pods_label(
        self, fangorn_docs, cluster, policy
    ):
        netpol = _one(fangorn_docs, "NetworkPolicy", policy)
        pod_labels = cluster["spec"]["podMetadata"]["labels"]
        valkey_rules = [
            rule
            for rule in netpol["spec"]["egress"]
            if {"protocol": "TCP", "port": 6379} in rule.get("ports", [])
        ]
        assert len(valkey_rules) == 1
        selectors = [
            peer["podSelector"]["matchLabels"] for peer in valkey_rules[0]["to"]
        ]
        assert selectors and all(
            sel.items() <= pod_labels.items() for sel in selectors
        ), (selectors, pod_labels)


class TestTheFangornChartRunsNoValkey:
    """The fangorn chart's own valkey.mode=local StatefulSet duplicated this
    chart's ValkeyCluster and is gone: mode is off|aws, and `local` fails the
    render instead of silently deploying no Valkey."""

    def _render_fangorn(self, *set_args: str) -> subprocess.CompletedProcess[str]:
        cmd = ["helm", "template", "fangorn", str(_FANGORN), "-f", str(_LOCAL_VALUES)]
        for arg in set_args:
            cmd += ["--set", arg]
        return subprocess.run(  # nosec B603 B607
            cmd, capture_output=True, text=True, timeout=120
        )

    @pytest.mark.parametrize("mode", ["local", "cluster"])
    def test_a_retired_mode_fails_the_render(self, mode):
        result = self._render_fangorn(f"valkey.mode={mode}", "valkey.url=")
        assert result.returncode != 0
        assert "valkey.mode" in result.stderr

    def test_local_names_the_replacement(self):
        result = self._render_fangorn("valkey.mode=local")
        assert "fangorn-data" in result.stderr

    @pytest.mark.parametrize(
        "set_args",
        [
            (),
            ("valkey.mode=aws", "valkey.url=", "valkey.aws.endpoint=cache.example"),
        ],
        ids=["off", "aws"],
    )
    def test_no_valkey_workload_or_service(self, set_args):
        result = self._render_fangorn(*set_args)
        assert result.returncode == 0, result.stderr
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        assert not [
            d
            for d in docs
            if d["kind"] in ("StatefulSet", "Deployment", "Service")
            and "valkey" in d["metadata"]["name"]
        ]

    def test_aws_mode_points_at_elasticache(self):
        result = self._render_fangorn(
            "valkey.mode=aws", "valkey.url=", "valkey.aws.endpoint=cache.example"
        )
        assert result.returncode == 0, result.stderr
        assert "rediss://cache.example:6379" in result.stdout


class TestNoGuidanceOffersTheRetiredMode:
    """Config comments that once said `valkey.mode: local` could run an
    in-cluster Valkey must not still offer the mode the render now refuses."""

    @pytest.mark.parametrize(
        "path",
        [
            _HELM.parent / "aws" / "lib" / "config" / "deployment-config.ts",
            _HELM.parent / "clusters" / "template" / "values.yaml",
            _HELM.parent / "config" / "deployments" / "template.yaml",
        ],
        ids=["deployment-config.ts", "clusters-template", "deployments-template"],
    )
    def test_it_does_not_mention_valkey_mode_local(self, path):
        text = path.read_text()
        assert "valkey.mode: local" not in text
        assert "`mode: local`" not in text

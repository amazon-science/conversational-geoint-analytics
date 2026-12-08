"""helm/observability's Fluent Bit: the FluentBit CR and its Cluster* pipeline.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_observability_fluent_bit.py

The Fluent Operator turns these CRs into the log-shipping DaemonSet. What must
hold of them:

- the pipeline on AWS: the narrow fangorn-* tail, the CRI parser, the
  kubernetes filter, and CloudWatch Logs at /fangorn/<env>/platform with the
  per-pod stream prefix, auto-create and format;
- the pod: image, resources, tolerations, probes, /var/log read-only, and
  a ServiceAccount of its own with its own Pod Identity association (the
  operator runs the DaemonSet under, and owns, a ServiceAccount named after the
  CR, so the CR is never named after the shared fangorn-observability one);
- locally, the pipeline into the otel-collector over OTLP/HTTP;
- every Cluster* plugin is selected by the one ClusterFluentBitConfig, whose
  rendered Secret lands where the DaemonSet can mount it;
- nothing hand-rolled is left in the chart.
"""

from __future__ import annotations

import re

import pytest
from helm_test_helpers import (
    CLUSTERS_DIR,
    HELM_ROOT,
    INFRA_ROOT,
    OBSERVABILITY_API_VERSIONS,
    helm_template_chart,
    observability_deploy_values,
)

_CHART = HELM_ROOT / "observability"
_API = OBSERVABILITY_API_VERSIONS
_ENV = "review13"
_NAMESPACE = "fangorn-observability"
_SA = "fangorn-observability"
_FLUENT_BIT = "fangorn-fluent-bit"
_KINDS = {
    "FluentBit",
    "ClusterFluentBitConfig",
    "ClusterInput",
    "ClusterFilter",
    "ClusterParser",
    "ClusterOutput",
}


def _render(track: str = "aws", **extra: str) -> list[dict]:
    values = {"track": track, **observability_deploy_values(), **extra}
    if track == "aws":
        values |= {"aws.environment": _ENV, "aws.region": "us-east-1"}
    return helm_template_chart(_CHART, api_versions=_API, **values)


def _one(manifests: list[dict], kind: str) -> dict:
    found = [m for m in manifests if m["kind"] == kind]
    assert len(found) == 1, [m["metadata"]["name"] for m in found]
    return found[0]


def _fluent(manifests: list[dict]) -> list[dict]:
    return [m for m in manifests if m["apiVersion"].startswith("fluentbit.fluent.io/")]


def _pin(var: str) -> str:
    text = (INFRA_ROOT / "operator-versions.env").read_text()
    match = re.search(rf"^{var}=(\S+)$", text, re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


class TestTheCrs:
    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_one_of_each_kind_per_track(self, track: str) -> None:
        kinds = sorted(m["kind"] for m in _fluent(_render(track)))
        assert kinds == sorted(_KINDS)

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_nothing_hand_rolled_remains(self, track: str) -> None:
        """The operator owns the DaemonSet; the chart renders no workload for it."""
        for doc in _render(track):
            assert doc["kind"] != "DaemonSet", doc["metadata"]["name"]
            assert "fluent" not in doc["metadata"]["name"] or doc["kind"] in _KINDS, (
                f"{doc['kind']}/{doc['metadata']['name']}"
            )

    def test_local_can_turn_it_off(self) -> None:
        assert not _fluent(_render("local", **{"fluentBit.enabled": "false"}))

    def test_aws_always_ships_logs(self) -> None:
        assert _fluent(_render("aws", **{"fluentBit.enabled": "false"}))

    def test_it_fails_clearly_without_the_operator_api(self) -> None:
        with pytest.raises(AssertionError, match=r"fluentbit\.fluent\.io/v1alpha2"):
            helm_template_chart(
                _CHART,
                api_versions=tuple(a for a in _API if not a.startswith("fluentbit.")),
                **observability_deploy_values(),
            )

    def test_every_plugin_is_selected_by_the_config(self) -> None:
        manifests = _render("aws")
        spec = _one(manifests, "ClusterFluentBitConfig")["spec"]
        selectors = {
            "ClusterInput": spec["inputSelector"]["matchLabels"],
            "ClusterFilter": spec["filterSelector"]["matchLabels"],
            "ClusterParser": spec["parserSelector"]["matchLabels"],
            "ClusterOutput": spec["outputSelector"]["matchLabels"],
        }
        for kind, labels in selectors.items():
            assert labels, kind
            plugin = _one(manifests, kind)
            for key, value in labels.items():
                assert plugin["metadata"]["labels"].get(key) == value, kind

    def test_the_fluent_bit_cr_names_the_config(self) -> None:
        manifests = _render("aws")
        config = _one(manifests, "ClusterFluentBitConfig")
        fluent_bit = _one(manifests, "FluentBit")
        assert fluent_bit["spec"]["fluentBitConfigName"] == config["metadata"]["name"]

    def test_the_config_secret_lands_in_the_release_namespace(self) -> None:
        """Without spec.namespace the operator writes it to its own namespace,
        and the FluentBit reconciler waits for a Secret that never appears."""
        spec = _one(_render("aws"), "ClusterFluentBitConfig")["spec"]
        assert spec["namespace"] == "default"  # helm template's release namespace


def _service_accounts_run_under(manifests: list[dict]) -> set[str]:
    """Every ServiceAccount a chart workload other than Fluent Bit runs under."""
    names: set[str] = set()
    for doc in manifests:
        if doc["kind"] == "OpenTelemetryCollector":
            names.add(doc["spec"].get("serviceAccount", ""))
        pod = doc.get("spec", {}).get("template", {}).get("spec", {})
        names.add(pod.get("serviceAccountName", ""))
        job = doc.get("spec", {}).get("jobTemplate", {}).get("spec", {})
        names.add(job.get("template", {}).get("spec", {}).get("serviceAccountName", ""))
    return names - {""}


class TestPodIdentityAndPod:
    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_cr_has_a_service_account_of_its_own(self, track: str) -> None:
        """The operator runs the DaemonSet under a ServiceAccount named after the
        CR and takes controller ownership of it, so deleting the CR (helm
        uninstall, make clean, fluentBit.enabled=false) garbage-collects it. It
        must never be the shared fangorn-observability one the ADOT collector and
        the canary run under, nor any other workload's."""
        manifests = _render(track, **{"canary.enabled": "true"})
        name = _one(manifests, "FluentBit")["metadata"]["name"]
        assert name not in _service_accounts_run_under(manifests) | {_SA}
        assert name == _FLUENT_BIT

    @pytest.mark.parametrize("env", ["review", "integ", "template"])
    def test_no_cluster_config_creates_the_operators_service_account(
        self, env: str
    ) -> None:
        """apply-cluster-config's accounts are not the operator's to own."""
        text = (CLUSTERS_DIR / env / "infrastructure.yaml").read_text()
        assert f"  name: {_SA}\n  namespace: {_NAMESPACE}\n" in text
        assert f"name: {_FLUENT_BIT}\n" not in text

    def test_cdk_names_the_same_service_account(self) -> None:
        """CloudWatch Logs credentials come from the observability role's Pod
        Identity association for SERVICE_ACCOUNTS.fluentBit (eks-stack.test.ts
        pins the association): the chart and CDK must agree on the name."""
        constants = (INFRA_ROOT / "aws/lib/config/constants.ts").read_text()
        assert f'  fluentBit: "{_FLUENT_BIT}",\n' in constants

    def test_image_is_the_pin_and_required(self) -> None:
        image = _one(_render("aws"), "FluentBit")["spec"]["image"]
        assert image == (
            "ghcr.io/fluent/fluent-operator/fluent-bit:"
            + _pin("FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION")
        )
        # Unset, it is the chart's copy of the same pin (sync-derived-versions.py
        # keeps it in step); emptied, the render still refuses.
        default = _one(helm_template_chart(_CHART, api_versions=_API), "FluentBit")
        assert default["spec"]["image"] == image
        with pytest.raises(AssertionError, match=r"fluentBit\.image\.tag is required"):
            helm_template_chart(
                _CHART, api_versions=_API, **{"fluentBit.image.tag": ""}
            )

    def test_the_ecr_mirror_replaces_the_registry(self) -> None:
        image = _one(
            _render(
                "aws",
                **{
                    "fluentBit.image.registry": "",
                    "fluentBit.image.repository": "ecr.example/fangorn-x/fluent/fluent-operator/fluent-bit",
                },
            ),
            "FluentBit",
        )["spec"]["image"]
        assert image.startswith(
            "ecr.example/fangorn-x/fluent/fluent-operator/fluent-bit:"
        )

    @pytest.mark.parametrize("track", ["aws", "local"])
    def test_it_can_always_schedule_on_a_full_node(self, track: str) -> None:
        """A DaemonSet pod must preempt to land on a node that is already full.

        Without a priority class the pod ties with every app pod at 0, so the
        scheduler finds no preemption victim: on review6 (2026-11-02) one node
        sat at 7750m of CPU requests, its Fluent Bit pod stayed Pending for
        3.5h ("Insufficient cpu ... No preemption victims found"), and every
        deploy:helm-observability timed out waiting for the rollout.
        """
        spec = _one(_render(track), "FluentBit")["spec"]
        assert spec["priorityClassName"] == "system-node-critical"

    def test_resources_tolerations_and_probes(self) -> None:
        spec = _one(_render("aws"), "FluentBit")["spec"]
        assert spec["resources"] == {
            "requests": {"memory": "50Mi", "cpu": "50m"},
            "limits": {"memory": "128Mi", "cpu": "200m"},
        }
        assert spec["tolerations"] == [{"operator": "Exists"}]
        assert spec["livenessProbe"] == {
            "httpGet": {"path": "/api/v1/health", "port": 2020},
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
            "failureThreshold": 5,
        }
        assert spec["readinessProbe"] == {
            "httpGet": {"path": "/api/v1/health", "port": 2020},
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
            "failureThreshold": 6,
        }
        assert spec["disableService"] is True

    def test_containerd_mounts_only_var_log_read_only(self) -> None:
        spec = _one(_render("aws"), "FluentBit")["spec"]
        assert spec["disableLogVolumes"] is True
        assert spec["volumes"] == [{"name": "varlog", "hostPath": {"path": "/var/log"}}]
        assert spec["volumesMounts"] == [
            {"name": "varlog", "mountPath": "/var/log", "readOnly": True}
        ]

    def test_memory_buffers_and_no_position_db(self) -> None:
        manifests = _render("aws")
        assert "positionDB" not in _one(manifests, "FluentBit")["spec"]
        tail = _one(manifests, "ClusterInput")["spec"]["tail"]
        assert tail["storageType"] == "memory"
        assert "db" not in tail
        assert (
            "storage"
            not in _one(manifests, "ClusterFluentBitConfig")["spec"]["service"]
        )
        assert not [
            m
            for m in manifests
            if m["kind"] == "PersistentVolumeClaim"
            and "fluent" in m["metadata"]["name"]
        ]


class TestThePipeline:
    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_tail_stays_narrow(self, track: str) -> None:
        tail = _one(_render(track), "ClusterInput")["spec"]["tail"]
        assert tail["path"] == "/var/log/containers/fangorn-*.log"
        assert tail["tag"] == "kube.*"
        assert tail["memBufLimit"] == "5MB"
        assert tail["skipLongLines"] is True
        assert tail["refreshIntervalSeconds"] == 10

    def test_it_never_tails_its_own_pods(self) -> None:
        """Named after the CR, its pods match fangorn-* too."""
        tail = _one(_render("aws"), "ClusterInput")["spec"]["tail"]
        assert tail["excludePath"] == (
            f"/var/log/containers/{_FLUENT_BIT}-*_default_fluent-bit-*.log"
        )

    def test_the_cri_parser_is_the_one_it_always_was(self) -> None:
        manifests = _render("aws")
        parser = _one(manifests, "ClusterParser")
        assert (
            _one(manifests, "ClusterInput")["spec"]["tail"]["parser"]
            == (parser["metadata"]["name"])
        )
        assert parser["spec"] == {
            "regex": {
                "regex": r"^(?<time>[^ ]+) (?<stream>stdout|stderr) (?<logtag>[^ ]*) (?<log>.*)$",
                "timeKey": "time",
                "timeFormat": "%Y-%m-%dT%H:%M:%S.%L%z",
            }
        }

    def test_only_its_own_parsers_are_loaded(self) -> None:
        service = _one(_render("aws"), "ClusterFluentBitConfig")["spec"]["service"]
        assert service["parsersFile"] == "/fluent-bit/config/parsers.conf"
        assert service["httpServer"] is True
        assert service["httpPort"] == 2020
        assert service["healthCheck"] is True
        assert service["flushSeconds"] == 5

    def test_the_kubernetes_filter(self) -> None:
        spec = _one(_render("aws"), "ClusterFilter")["spec"]
        assert spec["match"] == "kube.*"
        assert spec["filters"] == [
            {
                "kubernetes": {
                    "mergeLog": True,
                    "k8sLoggingParser": True,
                    "labels": True,
                    "annotations": False,
                }
            }
        ]

    def test_aws_ships_to_the_environments_cloudwatch_group(self) -> None:
        output = _one(_render("aws"), "ClusterOutput")["spec"]
        assert output["match"] == "kube.*"
        assert output["cloudWatch"] == {
            "region": "us-east-1",
            "logGroupName": f"/fangorn/{_ENV}/platform",
            "logStreamPrefix": "${HOSTNAME}-",
            "autoCreateGroup": True,
            "logFormat": "json/emf",
        }
        assert "opentelemetry" not in output

    def test_local_ships_to_the_otel_collector(self) -> None:
        manifests = _render("local")
        output = _one(manifests, "ClusterOutput")["spec"]
        assert output["opentelemetry"] == {
            "host": "otel-collector.default.svc",
            "port": 4318,
            "logsUri": "/v1/logs",
            "logsBodyKeyAttributes": True,
        }
        assert output["logLevel"] == "warning"
        assert "cloudWatch" not in output
        # ...which receives OTLP/HTTP on that port and has a logs pipeline.
        collector = _one(manifests, "OpenTelemetryCollector")["spec"]["config"]
        assert collector["receivers"]["otlp"]["protocols"]["http"]["endpoint"] == (
            "0.0.0.0:4318"
        )
        assert collector["service"]["pipelines"]["logs"]["exporters"] == ["debug"]

    def test_aws_requires_its_region_and_environment(self) -> None:
        with pytest.raises(AssertionError, match=r"aws\.region is required"):
            helm_template_chart(
                _CHART,
                api_versions=_API,
                track="aws",
                **{"aws.environment": _ENV},
                **observability_deploy_values(),
            )


class TestContainerRuntime:
    def test_docker_reads_json_file_logs_from_its_root(self) -> None:
        manifests = _render(
            "local",
            **{
                "fluentBit.containerRuntime": "docker",
                "fluentBit.containerLogRealPath": "/data/docker/containers",
            },
        )
        parser = _one(manifests, "ClusterParser")
        assert parser["spec"] == {
            "json": {"timeKey": "time", "timeFormat": "%Y-%m-%dT%H:%M:%S.%L"}
        }
        tail = _one(manifests, "ClusterInput")["spec"]["tail"]
        assert tail["parser"] == parser["metadata"]["name"]
        spec = _one(manifests, "FluentBit")["spec"]
        assert {
            "name": "docker-containers",
            "hostPath": {"path": "/data/docker/containers"},
        } in spec["volumes"]
        assert {
            "name": "docker-containers",
            "mountPath": "/data/docker/containers",
            "readOnly": True,
        } in spec["volumesMounts"]

    def test_docker_needs_its_log_path(self) -> None:
        with pytest.raises(AssertionError, match=r"containerLogRealPath is required"):
            _render("local", **{"fluentBit.containerRuntime": "docker"})

    def test_an_unknown_runtime_fails(self) -> None:
        with pytest.raises(AssertionError, match=r"must be containerd or docker"):
            _render("local", **{"fluentBit.containerRuntime": "crio"})


class TestInotify:
    def test_inotify_by_default(self) -> None:
        manifests = _render("aws")
        assert "args" not in _one(manifests, "FluentBit")["spec"]
        assert (
            "disableInotifyWatcher"
            not in (_one(manifests, "ClusterInput")["spec"]["tail"])
        )

    def test_polling_when_inotify_is_off(self) -> None:
        manifests = _render("local", **{"fluentBit.inotify": "false"})
        assert _one(manifests, "FluentBit")["spec"]["args"] == ["--poll"]
        tail = _one(manifests, "ClusterInput")["spec"]["tail"]
        assert tail["disableInotifyWatcher"] is True

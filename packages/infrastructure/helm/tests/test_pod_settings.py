"""Chart-wide pod settings: pull secrets, extra env, volumes and mounts.

An operator sets four values once: `global.imagePullSecrets`,
`global.extraEnv`, `global.extraVolumes` and `global.extraVolumeMounts`. The
promises:

- every pod the fangorn chart deploys pulls with the secret, and every
  container in it (init containers and Spark pods included) gets the volume,
  the mount and the env, the env after the container's own;
- the chart-owned ServiceAccounts carry the pull secret;
- the auth, observability and fangorn-data charts take the same four values,
  on each operator CR's own pod fields where the operator runs the workload
  (CloudNativePG and Valkey take less: no field for arbitrary volumes), and the
  gateway chart the pull secrets alone, on the Envoy proxy pod;
- the defaults add nothing to any pod, not even an empty list;
- db-init's db-iam-bootstrap and the AWS-track ADOT collector (the `otel`
  OpenTelemetryCollector CR) take the pull secret but no env or mounts;
- a pod declares the extra volume only when one of its containers mounts it.

The exceptions and their reasons are in docs/deployment/configuration-reference.md
("Pod settings for every workload"). Pod specs are found by shape (any object
with a `containers` list), so a new workload that skips the helpers fails here.
"""

from __future__ import annotations

import subprocess  # nosec B404
import tempfile
from pathlib import Path

import pytest
import yaml
from helm_test_helpers import (
    CHART_PATH,
    HELM_ROOT,
    OBSERVABILITY_API_VERSIONS,
    TEST_NAMESPACE,
    deep_merge,
    helm_template_chart,
    render_aws_env,
    render_local_env,
    service_accounts,
)
from render_invariants import pod_containers, pod_specs

PULL_SECRET = {"name": "registry-credentials"}
EXTRA_ENV = {"name": "AWS_CONFIG_FILE", "value": "/etc/fangorn/aws/config"}
EXTRA_VOLUME = {
    "name": "aws-config",
    "configMap": {"name": "aws-config", "defaultMode": 493},
}
EXTRA_MOUNT = {"name": "aws-config", "mountPath": "/etc/fangorn/aws", "readOnly": True}
POD_SETTINGS_SET = {"global.imagePullSecrets[0].name": PULL_SECRET["name"]}
POD_SETTINGS = {
    "global": {
        "imagePullSecrets": [PULL_SECRET],
        "extraEnv": [EXTRA_ENV],
        "extraVolumes": [EXTRA_VOLUME],
        "extraVolumeMounts": [EXTRA_MOUNT],
    }
}

# Everything optional switched on, so every pod-bearing template renders: the
# streaming and MLOps subsystems and, on AWS, IAM database auth, which adds
# db-init's db-iam-bootstrap container. (This fork has no in-cluster Valkey in
# the fangorn chart: locally it is the fangorn-data ValkeyCluster.)
_ALL_WORKLOADS = {
    "features": {"mlops": {"enabled": True}, "streaming": {"enabled": True}},
    "mlops": {"enabled": True},
    "sparkCompaction": {"enabled": True, "tables": "db.t"},
    "litellm": {"enabled": True, "config": "model_list: []"},
    "ollama": {"enabled": True},
}
_AWS_SCENARIO = deep_merge(_ALL_WORKLOADS, {"database": {"iamAuth": True}})

# Every pod owner those scenarios render. Pinned so that a render which quietly
# drops a workload cannot pass by having fewer pods to check.
_PLATFORM_POD_OWNERS = {
    "CronJob/fangorn-mlops-reaper",
    "CronJob/fangorn-script-scheduler",
    "Deployment/fangorn-entmoot",
    "Deployment/fangorn-entmoot-worker",
    "Deployment/fangorn-roots-geospatial-esri-1",
    "Deployment/fangorn-roots-geospatial-esri-2",
    "Deployment/fangorn-litellm",
    "Deployment/fangorn-mlflow",
    "Deployment/fangorn-roots-geospatial-ogc-noaa",
    "Deployment/fangorn-roots-geospatial-ogc-usgs",
    "Deployment/fangorn-ollama",
    "Deployment/fangorn-roots-platform-analytics",
    "Deployment/fangorn-roots-platform-artifacts",
    "Deployment/fangorn-roots-mlops-capabilities",
    "Deployment/fangorn-roots-geospatial-geoprocessing",
    "Deployment/fangorn-roots-mlops-kserve",
    "Deployment/fangorn-roots-mlops-training",
    "Deployment/fangorn-roots-connectors-openapi",
    "Deployment/fangorn-roots-geospatial-spatial-analytics",
    "Deployment/fangorn-roots-geospatial-stac",
    "Deployment/fangorn-roots-text-documents",
    "Deployment/fangorn-ui",
    "Deployment/fangorn-warden",
    "Deployment/fangorn-xylem",
    "Job/fangorn-db-init",
    "ScheduledSparkApplication/fangorn-spark-compaction",
    "ScheduledSparkApplication/fangorn-spark-manifests",
}

# Containers that take the pull secret and nothing else.
_PULL_SECRET_ONLY = {"db-iam-bootstrap"}

_AWS = {"region": "us-east-1", "environment": "review1"}

# The plain (non-operator) pods of the other charts, in the scenarios that
# render all of them: Tempo, and the canary on the AWS track.
_OTHER_CHARTS = {
    "observability": [{}, {"track": "aws", "aws": _AWS, "canary": {"enabled": True}}],
}

# What each chart needs to render at all (the deploy scripts --set these).
_CHART_SETS = {
    "auth": {
        "postgresql.imageName": "ghcr.io/cloudnative-pg/postgresql:test",
        "keycloak.image.tag": "26.8.1",
        "keycloak.hostname": "http://localhost:8080",
    },
    "observability": {"fluentBit.image.tag": "4.0.0"},
    "fangorn-data": {
        "postgresql.imageName": "ghcr.io/cloudnative-pg/postgresql:test",
        "valkey.image": "docker.io/valkey/valkey:test",
    },
}


def _render(scenario: str, settings: dict) -> list[dict]:
    if scenario == "aws":
        return render_aws_env("review", overrides=deep_merge(_AWS_SCENARIO, settings))
    return render_local_env(deep_merge(_ALL_WORKLOADS, settings))


def _render_chart(chart: str, values: dict) -> list[dict]:
    """`helm template` one of the other charts with a values file, its required
    --sets and every operator API it gates its CRs on."""
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
        yaml.safe_dump(values, handle)
    cmd = ["helm", "template", "t", str(HELM_ROOT / chart), "-f", handle.name]
    cmd += ["--namespace", f"fangorn-{chart}"]
    for api_version in OBSERVABILITY_API_VERSIONS:
        cmd += ["--api-versions", api_version]
    for key, value in _CHART_SETS.get(chart, {}).items():
        cmd += ["--set", f"{key}={value}"]
    try:
        result = subprocess.run(  # nosec B603 B607
            cmd, capture_output=True, text=True, timeout=60
        )
    finally:
        Path(handle.name).unlink(missing_ok=True)
    assert result.returncode == 0, f"{chart} render failed:\n{result.stderr}"
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _cr(docs: list[dict], kind: str) -> dict:
    (doc,) = [d for d in docs if d["kind"] == kind]
    return doc["spec"]


def _containers_missing_settings(specs: list[tuple[str, dict]]) -> list[str]:
    """`<owner>:<container>` for each container whose pod lacks the pull secret,
    and each container outside _PULL_SECRET_ONLY that lacks the mount, the env as
    its last entry, or the volume on its pod."""
    missing = []
    for owner, spec in specs:
        has_pull_secret = spec.get("imagePullSecrets") == [PULL_SECRET]
        has_volume = EXTRA_VOLUME in spec.get("volumes", [])
        for container in pod_containers(spec):
            takes_everything = container["name"] not in _PULL_SECRET_ONLY
            has_mount_and_env = (
                EXTRA_MOUNT in container.get("volumeMounts", [])
                and container.get("env", [None])[-1] == EXTRA_ENV
            )
            if not has_pull_secret or (
                takes_everything and not (has_volume and has_mount_and_env)
            ):
                missing.append(f"{owner}:{container['name']}")
    return missing


def _pods_with_unmounted_volume(specs: list[tuple[str, dict]]) -> list[str]:
    """Pods that declare the extra volume though none of their containers
    mounts it, so a missing ConfigMap would hold the pod for nothing."""
    return [
        owner
        for owner, spec in specs
        if EXTRA_VOLUME in spec.get("volumes", [])
        and not any(
            EXTRA_MOUNT in c.get("volumeMounts", []) for c in pod_containers(spec)
        )
    ]


def _spark_template_has_settings(app: dict, role: str) -> bool:
    """A ScheduledSparkApplication role's pod template holds the pull secret and
    volume, and its one container, named as Spark names that role's container,
    the env and mount. Spark merges the template by container name, so any
    other name renders cleanly and is ignored."""
    spec = app["spec"]["template"][role].get("template", {}).get("spec", {})
    return (
        spec.get("imagePullSecrets") == [PULL_SECRET]
        and spec.get("volumes") == [EXTRA_VOLUME]
        and spec.get("containers")
        == [
            {
                "name": f"spark-kubernetes-{role}",
                "env": [EXTRA_ENV],
                "volumeMounts": [EXTRA_MOUNT],
            }
        ]
    )


def _keys_added_by_default(specs: list[tuple[str, dict]]) -> list[str]:
    """Pull secrets, or empty env / volume / mount lists, on unconfigured pods."""
    return [
        f"{owner}:{key}"
        for owner, spec in specs
        for holder in (spec, *pod_containers(spec))
        for key in ("imagePullSecrets", "volumes", "volumeMounts", "env")
        if key in holder and (key == "imagePullSecrets" or not holder[key])
    ]


@pytest.fixture(scope="module", params=["aws", "local"])
def configured(request: pytest.FixtureRequest) -> list[dict]:
    return _render(request.param, POD_SETTINGS)


@pytest.fixture(scope="module", params=["aws", "local"])
def unconfigured(request: pytest.FixtureRequest) -> list[dict]:
    return _render(request.param, {})


class TestEveryPlatformPodCarriesTheSettings:
    def test_the_render_reaches_every_workload(self, configured: list[dict]) -> None:
        owners = {owner for owner, _ in pod_specs(configured)}
        assert owners == _PLATFORM_POD_OWNERS
        assert any(spec.get("initContainers") for _, spec in pod_specs(configured))

    def test_every_container_has_the_pull_secret_volume_mount_and_env_last(
        self, configured: list[dict]
    ) -> None:
        missing = _containers_missing_settings(list(pod_specs(configured)))
        assert not missing, f"containers without the pod settings: {missing}"

    def test_no_pod_declares_a_volume_nothing_mounts(
        self, configured: list[dict]
    ) -> None:
        unmounted = _pods_with_unmounted_volume(list(pod_specs(configured)))
        assert not unmounted, unmounted

    def test_every_spark_role_carries_them_in_its_pod_template(
        self, configured: list[dict]
    ) -> None:
        roles = [
            (app, role)
            for app in configured
            if app["kind"] == "ScheduledSparkApplication"
            for role in ("driver", "executor")
        ]
        assert roles
        wrong = [
            f"{app['metadata']['name']}:{role}"
            for app, role in roles
            if not _spark_template_has_settings(app, role)
        ]
        assert not wrong, wrong

    def test_the_chart_owned_service_accounts_carry_the_pull_secret(
        self, configured: list[dict]
    ) -> None:
        """On EKS as on k3s: the chart owns the accounts the runtime pods run as."""
        accounts = service_accounts(configured)
        expected = {
            ("fangorn-mlops", "fangorn-platform"),
            ("fangorn-mlops", "fangorn-predictor"),
            (TEST_NAMESPACE, "fangorn-platform"),
        }
        for key in expected:
            assert accounts[key].get("imagePullSecrets") == [PULL_SECRET], key


# A render that includes each _PULL_SECRET_ONLY container, all four settings
# set, and whether its pod still declares the extra volume: db-init's other
# containers mount it, while the collector is alone in its pod.
_PULL_SECRET_ONLY_RENDERS = {
    "db-iam-bootstrap": (lambda: _render("aws", POD_SETTINGS), True),
}


class TestContainersThatTakeOnlyThePullSecret:
    @pytest.mark.parametrize("name", sorted(_PULL_SECRET_ONLY_RENDERS))
    def test_it_takes_the_pull_secret_and_no_env_or_mount(self, name: str) -> None:
        render_it, pod_keeps_the_volume = _PULL_SECRET_ONLY_RENDERS[name]
        (spec,) = [
            spec
            for _, spec in pod_specs(render_it())
            if name in {c["name"] for c in pod_containers(spec)}
        ]
        (container,) = [c for c in pod_containers(spec) if c["name"] == name]
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        assert EXTRA_ENV not in container.get("env", [])
        assert EXTRA_MOUNT not in container.get("volumeMounts", [])
        assert (EXTRA_VOLUME in spec.get("volumes", [])) is pod_keeps_the_volume


class TestDefaultsAddNothing:
    def test_no_pull_secrets_and_no_empty_lists(self, unconfigured: list[dict]) -> None:
        added = _keys_added_by_default(list(pod_specs(unconfigured)))
        assert not added, added

    def test_no_spark_pod_template(self, unconfigured: list[dict]) -> None:
        spark_templates = [
            f"{doc['metadata']['name']}:{role}"
            for doc in unconfigured
            if doc["kind"] == "ScheduledSparkApplication"
            for role in ("driver", "executor")
            if "template" in doc["spec"]["template"][role]
        ]
        assert not spark_templates, spark_templates

    def test_no_service_account_pull_secrets(self, unconfigured: list[dict]) -> None:
        accounts = [
            name
            for name, sa in service_accounts(unconfigured).items()
            if "imagePullSecrets" in sa
        ]
        assert not accounts, accounts


class TestTheOtherChartsTakeTheSameSettings:
    @pytest.mark.parametrize(
        ("chart", "scenario"),
        [(c, s) for c, scenarios in _OTHER_CHARTS.items() for s in scenarios],
    )
    def test_every_pod_carries_them_and_defaults_add_nothing(
        self, chart: str, scenario: dict
    ) -> None:
        configured = list(
            pod_specs(_render_chart(chart, deep_merge(scenario, POD_SETTINGS)))
        )
        assert configured
        assert not _containers_missing_settings(configured)
        assert not _pods_with_unmounted_volume(configured)
        assert not _keys_added_by_default(
            list(pod_specs(_render_chart(chart, scenario)))
        )


class TestTheOperatorCRsTakeThem:
    """Operator-run pods get the settings through their CR's own fields; the
    operator copies them onto the pods it creates. Defaults add none of them."""

    @staticmethod
    def _both(chart: str, kind: str, scenario: dict | None = None):
        scenario = scenario or {}
        configured = _cr(_render_chart(chart, deep_merge(scenario, POD_SETTINGS)), kind)
        unconfigured = _cr(_render_chart(chart, scenario), kind)
        return configured, unconfigured

    def test_keycloak(self) -> None:
        spec, bare = self._both("auth", "Keycloak")
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        assert spec["env"][-1] == EXTRA_ENV
        pod = spec["unsupported"]["podTemplate"]["spec"]
        assert pod["volumes"] == [EXTRA_VOLUME]
        assert pod["containers"] == [
            {"name": "keycloak", "volumeMounts": [EXTRA_MOUNT]}
        ]
        assert "imagePullSecrets" not in bare and "unsupported" not in bare
        assert EXTRA_ENV not in bare["env"]

    @pytest.mark.parametrize("chart", ["auth", "fangorn-data"])
    def test_cloudnative_pg_takes_pull_secrets_and_env_only(self, chart: str) -> None:
        """The Cluster has no field for arbitrary volumes (docs: Pod settings)."""
        spec, bare = self._both(chart, "Cluster")
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        if chart == "auth":
            assert spec["env"] == [EXTRA_ENV]
        assert "volumes" not in spec
        assert "imagePullSecrets" not in bare and "env" not in bare

    def test_valkey_takes_the_pull_secret_only(self) -> None:
        spec, bare = self._both("fangorn-data", "ValkeyCluster")
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        assert "imagePullSecrets" not in bare

    def test_grafana(self) -> None:
        spec, bare = self._both("observability", "Grafana")
        pod = spec["deployment"]["spec"]["template"]["spec"]
        assert pod["imagePullSecrets"] == [PULL_SECRET]
        assert pod["volumes"] == [EXTRA_VOLUME]
        (grafana,) = [c for c in pod["containers"] if c["name"] == "grafana"]
        assert grafana["env"] == [EXTRA_ENV]
        assert grafana["volumeMounts"] == [EXTRA_MOUNT]
        bare_pod = bare["deployment"]["spec"]["template"]["spec"]
        assert not {"imagePullSecrets", "volumes"} & set(bare_pod)

    def test_fluent_bit(self) -> None:
        spec, bare = self._both("observability", "FluentBit")
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        assert spec["envVars"] == [EXTRA_ENV]
        assert spec["volumes"][-1] == EXTRA_VOLUME
        assert spec["volumesMounts"][-1] == EXTRA_MOUNT
        assert "imagePullSecrets" not in bare and "envVars" not in bare
        assert EXTRA_VOLUME not in bare["volumes"]

    def test_the_local_collector_takes_all_four(self) -> None:
        spec, bare = self._both("observability", "OpenTelemetryCollector")
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        assert spec["env"] == [EXTRA_ENV]
        assert spec["volumes"] == [EXTRA_VOLUME]
        assert spec["volumeMounts"] == [EXTRA_MOUNT]
        assert not {"imagePullSecrets", "env", "volumes", "volumeMounts"} & set(bare)

    def test_the_aws_adot_collector_takes_the_pull_secret_only(self) -> None:
        """FROM scratch, keeps its Pod Identity role: no site env or mounts."""
        spec, _ = self._both(
            "observability", "OpenTelemetryCollector", {"track": "aws", "aws": _AWS}
        )
        assert spec["imagePullSecrets"] == [PULL_SECRET]
        assert not {"env", "volumes", "volumeMounts"} & set(spec)


def _envoy_deployment(values: dict) -> dict:
    docs = _render_chart("gateway", values)
    proxy = next(d for d in docs if d["kind"] == "EnvoyProxy")
    return proxy["spec"]["provider"]["kubernetes"]["envoyDeployment"]


class TestTheEnvoyProxyPod:
    """Envoy Gateway builds the proxy pod from the EnvoyProxy resource. The
    gateway takes the same global values file as every chart, so the other
    three settings reach it too, and must render nothing."""

    @pytest.mark.parametrize("replicas", [1, 2])
    def test_the_proxy_pod_takes_the_pull_secrets_alone(self, replicas: int) -> None:
        deployment = _envoy_deployment(
            deep_merge(POD_SETTINGS, {"envoyProxy": {"replicas": replicas}})
        )
        assert deployment["pod"]["imagePullSecrets"] == [PULL_SECRET]
        assert "volumes" not in deployment["pod"]
        assert "container" not in deployment
        assert ("topologySpreadConstraints" in deployment["pod"]) == (replicas > 1)

    def test_the_mirrored_image_gets_no_env_or_mounts(self) -> None:
        deployment = _envoy_deployment(
            deep_merge(POD_SETTINGS, {"envoyProxy": {"image": "mirror/envoy:v1"}})
        )
        assert deployment["container"] == {"image": "mirror/envoy:v1"}

    def test_defaults_add_no_pod_or_container_block(self) -> None:
        deployment = _envoy_deployment({})
        assert "pod" not in deployment
        assert "container" not in deployment


class TestTheEnvoyProxyImage:
    """The proxy image follows global.imageRegistry like every other chart's
    images, and an explicit envoyProxy.image still wins."""

    def test_the_registry_gives_the_mirrored_upstream_path_and_tag(self) -> None:
        values = yaml.safe_load((HELM_ROOT / "gateway" / "values.yaml").read_text())
        proxy = values["envoyProxy"]
        deployment = _envoy_deployment({"global": {"imageRegistry": "r/fangorn-e"}})
        assert deployment["container"] == {
            "image": f"r/fangorn-e/envoyproxy/envoy:{proxy['tag']}"
        }

    def test_an_explicit_image_wins(self) -> None:
        deployment = _envoy_deployment({
            "global": {"imageRegistry": "r/fangorn-e"},
            "envoyProxy": {"image": "x/envoy:1"},
        })
        assert deployment["container"] == {"image": "x/envoy:1"}


class TestAPlainInstallCreatesItsServiceAccount:
    def test_the_pods_run_as_the_account_the_chart_creates(self) -> None:
        """A plain `helm install` owns the platform ServiceAccount, so the
        pull secrets on it reach the pods roots-mlops-training creates at runtime."""
        docs = helm_template_chart(CHART_PATH, **POD_SETTINGS_SET)
        accounts = {
            (d["metadata"]["namespace"], d["metadata"]["name"]): d
            for d in docs
            if d["kind"] == "ServiceAccount"
            and d["metadata"]["name"] in {"fangorn-platform", "fangorn-predictor"}
        }
        assert set(accounts) == {
            ("default", "fangorn-platform"),
            ("fangorn-mlops", "fangorn-platform"),
            ("fangorn-mlops", "fangorn-predictor"),
        }
        assert all(a["imagePullSecrets"] == [PULL_SECRET] for a in accounts.values())
        (xylem,) = [
            d
            for d in docs
            if d["kind"] == "Deployment" and d["metadata"]["name"].endswith("-xylem")
        ]
        assert xylem["spec"]["template"]["spec"]["serviceAccountName"] == (
            "fangorn-platform"
        )

"""install-operators.sh installs the operators from any registry, with a pull secret.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

A cluster of your own (k3s, air-gapped) is loaded with
`install.sh <env> --registry <registry>`, which pushes every operator image to
`<registry>/fangorn-<env>/<upstream path>` and every operator chart to
`oci://<registry>/fangorn-<env>-helm`. The charts' `global.imageRegistry` names
`<registry>/fangorn-<env>`, and `MODE=local install-operators.sh --values ...`
reads it, and the pull secret beside it, from the same files the fangorn chart
is installed with: the operators come from that layout, their pods get the pull
secret, and the merged features decide which operators install. `make dev` runs
the same code on its own values files, and EKS keeps its ECR. EKS takes the
Gateway API CRDs from the Envoy Gateway chart, experimental channel; every other
cluster renders the standard channel from gateway-crds-helm.

The fork's operators follow the same scheme: cert-manager and the
OpenTelemetry, Grafana and Fluent Operators in every profile, CloudNativePG and
the Keycloak Operator locally and on EKS only with the in-cluster Keycloak, and
the Valkey Operator locally only.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._install_operators_harness import (
    AWS_ENV,
    CHART_REPO,
    CHART_VERSIONS,
    COMPONENTS,
    CRD_CHARTS,
    CUSTOMER_ENV,
    ECR,
    ENV,
    EVERY_PROFILE,
    IN_CLUSTER_AUTH,
    INFRA,
    INSTALL_SH,
    LOCAL_ENV,
    LOCAL_ONLY,
    PREFIX,
    PULL_SECRET_KEYS,
    PULL_SECRET_LISTS,
    REGISTRY,
    SECRET,
    SHIP,
    SYSTEM_PATH,
    V,
    bin_dir,
    chart_file,
    full_values,
    images,
    installs,
    is_tagged,
    lite_values,
    make_charts_dir,
    make_tgz,
    ok,
    run_install_operators,
    set_values,
    site_file,
    site_values,
)

_EG_CRDS = "<tmp>/gateway-helm/charts/crds/crds"


_STANDARD_CHANNEL = (
    "--set crds.gatewayAPI.enabled=true"
    " --set crds.gatewayAPI.channel=standard"
    " --set crds.envoyGateway.enabled=true"
)
_ESTABLISHED = [
    "kubectl wait --for=condition=Established --timeout=60s"
    f" crd/{kind}.gateway.networking.k8s.io"
    for kind in ("gatewayclasses", "gateways", "httproutes")
]


def _eks_crd_calls(repo: str) -> list[str]:
    """EKS: the Envoy Gateway chart's own crds/, Gateway API's experimental channel."""
    eg = V["ENVOY_GATEWAY_VERSION"]
    return [
        f"helm pull {repo}/gateway-helm --version {eg} --untar -d <tmp>",
        f"kubectl apply --server-side --force-conflicts -f {_EG_CRDS}/gatewayapi-crds.yaml",
        f"kubectl apply --server-side --force-conflicts -f {_EG_CRDS}/generated/",
        *_ESTABLISHED,
    ]


def _local_crd_calls(repo: str) -> list[str]:
    """Every other cluster: Gateway API's standard channel, from gateway-crds-helm."""
    eg = V["ENVOY_GATEWAY_VERSION"]
    return [
        f"helm pull {repo}/gateway-crds-helm --version {eg} --untar -d <tmp>",
        f"helm template envoy-gateway-crds <tmp>/gateway-crds-helm {_STANDARD_CHANNEL}",
        "kubectl apply --server-side --force-conflicts -f <tmp>/crds.yaml",
        *_ESTABLISHED,
    ]


# Every namespace an operator installs into on MODE=local: the gateway, the
# fork's fangorn-infrastructure operators (every profile) and the Keycloak
# Operator's fangorn-auth.
_LOCAL_SECRET_NS = ["fangorn-gateway", "fangorn-infrastructure", "fangorn-auth"]

# The Keycloak Operator's manifests, which keycloak-operator.sh downloads.
_KEYCLOAK_FILES = "https://raw.githubusercontent.com/keycloak/keycloak-k8s-resources/"


def _from_the_pull(calls: list[str], release: str, args: list[str]) -> str:
    """The chart a release installs from: install_operator_with_crds installs
    from its own pull, so for those the source is what it pulled."""
    if not args[0].startswith("<tmp>/"):
        return args[0]
    assert release in CRD_CHARTS, release
    pulls = [c.split()[2] for c in calls if c.startswith("helm pull ")]
    found = [p for p in pulls if p.rstrip("/").endswith(f"/{release}") or p == release]
    assert len(found) == 1, (release, pulls)
    return found[0]


_TRAEFIK_PROBE = (
    "kubectl get helmcharts.helm.cattle.io traefik-crd -n kube-system --ignore-not-found"
    ' -o jsonpath={.metadata.name}{" "}{.metadata.deletionTimestamp}'
)


@pytest.fixture
def charts_dir(tmp_path: Path) -> Path:
    return make_charts_dir(tmp_path)


@pytest.fixture
def lite(tmp_path: Path) -> list[str]:
    return lite_values(tmp_path)


@pytest.fixture
def full(tmp_path: Path) -> list[str]:
    return full_values(tmp_path)


class TestTheCustomersRegistry:
    def test_the_lite_profile_installs_envoy_gateway_from_the_registry(
        self, tmp_path: Path, lite: list[str]
    ):
        """The registry and pull secret come from the values. No mlops, so no
        KServe and no fangorn-mlops secret; the fork's operators still install
        (test_the_lite_profile_installs_the_forks_operators)."""
        calls = ok(tmp_path, *lite, env=CUSTOMER_ENV)
        eg = V["ENVOY_GATEWAY_VERSION"]
        hook = "certgen.job.annotations.helm\\.sh/hook-delete-policy="
        envoy = calls.index(
            "helm list -a -n fangorn-gateway -f ^envoy-gateway$ -o json"
        )
        assert calls[: envoy + 2] == [
            *(
                f"kubectl get secret {SECRET} -n {ns} -o name"
                for ns in _LOCAL_SECRET_NS
            ),
            _TRAEFIK_PROBE,
            *_local_crd_calls(CHART_REPO),
            "helm list -a -n fangorn-gateway -f ^envoy-gateway$ -o json",
            f"helm upgrade --install envoy-gateway {CHART_REPO}/gateway-helm"
            f" --version {eg} -n fangorn-gateway --create-namespace"
            f" --set-string {hook}hook-succeeded\\,before-hook-creation"
            " --wait --timeout 10m"
            " --set global.images.envoyGateway.image="
            f"{PREFIX}/envoyproxy/gateway:{SHIP['envoy-gateway']}"
            " --set global.images.envoyProxy.image="
            f"{PREFIX}/envoyproxy/envoy:{V['ENVOY_PROXY_IMAGE_VERSION']}"
            f" --set global.imagePullSecrets[0].name={SECRET}",
        ]

    def test_the_lite_profile_installs_the_forks_operators(
        self, tmp_path: Path, lite: list[str]
    ):
        """cert-manager and the observability operators in every profile; on a
        cluster that is not EKS, CloudNativePG, the Keycloak Operator and the
        Valkey Operator too. Nothing of mlops or streaming."""
        calls = ok(tmp_path, *lite, env=CUSTOMER_ENV)
        assert set(installs(calls)) == {
            "envoy-gateway",
            *EVERY_PROFILE,
            *IN_CLUSTER_AUTH,
            *LOCAL_ONLY,
        }
        assert (
            "kubectl rollout status deploy/keycloak-operator -n fangorn-auth --timeout=300s"
            in calls
        )

    def test_the_forks_operators_take_their_images_from_the_registry(
        self, tmp_path: Path, lite: list[str]
    ):
        """Each at its operator-images.manifest path under the prefix, at its pin."""
        found = {
            r: images(set_values(a))
            for r, a in installs(ok(tmp_path, *lite, env=CUSTOMER_ENV)).items()
        }
        assert found["cloudnative-pg"]["image.repository"] == (
            f"{PREFIX}/cloudnative-pg/cloudnative-pg:{V['CNPG_OPERATOR_IMAGE_VERSION']}"
        )
        assert found["valkey-operator"]["image.repository"] == (
            f"{PREFIX}/valkey-io/valkey-operator:{V['VALKEY_OPERATOR_IMAGE_VERSION']}"
        )
        otel = found["opentelemetry-operator"]
        assert otel["manager.image.repository"] == (
            f"{PREFIX}/open-telemetry/opentelemetry-operator/opentelemetry-operator"
            f":{V['OTEL_OPERATOR_IMAGE_VERSION']}"
        )
        assert otel["manager.collectorImage.repository"] == (
            f"{PREFIX}/otel/opentelemetry-collector:{V['OTEL_COLLECTOR_IMAGE_VERSION']}"
        )
        assert found["grafana-operator"]["image.repository"] == (
            f"{PREFIX}/grafana/grafana-operator:{V['GRAFANA_OPERATOR_IMAGE_VERSION']}"
        )
        assert found["fluent-operator"]["operator.image.repository"] == (
            f"{PREFIX}/fluent/fluent-operator/fluent-operator"
            f":{V['FLUENT_OPERATOR_IMAGE_VERSION']}"
        )

    def test_the_keycloak_operator_takes_the_registry_and_the_secret(
        self, tmp_path: Path, lite: list[str]
    ):
        """keycloak-operator.sh is handed the same prefix and pull secret; what it
        renders from them is test_keycloak_operator.py's."""
        result, _ = run_install_operators(
            tmp_path,
            *lite,
            env={**CUSTOMER_ENV, "KEYCLOAK_ENV_LOG": str(tmp_path / "kc.env")},
            script=_keycloak_env_probe(tmp_path),
        )
        assert result.returncode == 0, result.stderr
        seen = dict(
            line.split("=", 1)
            for line in (tmp_path / "kc.env").read_text().splitlines()
        )
        assert seen == {"IMAGE_PREFIX": PREFIX, "PULL_SECRET": SECRET}

    def test_the_flags_override_the_values(self, tmp_path: Path, lite: list[str]):
        other = "harbor.example.com/mirror"
        calls = ok(
            tmp_path,
            *lite,
            "--registry",
            other,
            "--pull-secret",
            "other-pull",
            env=CUSTOMER_ENV,
        )
        found = set_values(installs(calls)["envoy-gateway"])
        assert installs(calls)["envoy-gateway"][0] == f"oci://{other}-helm/gateway-helm"
        assert found["global.images.envoyProxy.image"].startswith(
            f"{other}/envoyproxy/"
        )
        assert found["global.imagePullSecrets[0].name"] == "other-pull"
        assert "kubectl get secret other-pull -n fangorn-gateway -o name" in calls

    def test_the_bundles_charts_directory_is_a_source(
        self, tmp_path: Path, charts_dir: Path, lite: list[str]
    ):
        calls = ok(tmp_path, "--charts", str(charts_dir), *lite, env=CUSTOMER_ENV)
        assert not [c for c in calls if c.startswith("helm pull")], calls
        assert installs(calls)["envoy-gateway"][0] == (
            f"<t>/operators/charts/{chart_file('gateway-helm')}"
        )
        assert _local_crd_calls("x")[1] in calls
        assert _local_crd_calls("x")[2] in calls

    def test_another_oci_repository_is_a_source(self, tmp_path: Path, lite: list[str]):
        other = "oci://charts.example.com/operators"
        calls = ok(tmp_path, "--charts", other, *lite, env=CUSTOMER_ENV)
        assert installs(calls)["envoy-gateway"][0] == f"{other}/gateway-helm"
        assert _local_crd_calls(other)[0] in calls

    def test_nothing_reaches_aws_github_npx_or_a_public_registry(
        self, tmp_path: Path, charts_dir: Path, full: list[str]
    ):
        """No FANGORN_SKIP_CONFIG: no config resolver, no AWS."""
        files = _keycloak_files(tmp_path)
        calls = ok(
            tmp_path,
            "--charts",
            str(charts_dir),
            *full,
            env={**CUSTOMER_ENV, "OPERATOR_FILES_DIR": str(files)},
        )
        assert not [c for c in calls if c.startswith(("aws ", "npx ", "curl "))], calls
        for public in ("github.com", "docker.io", "ghcr.io", "quay.io", "apache.org"):
            assert not [c for c in calls if public in c], public

    def test_the_pods_of_every_operator_chart_get_the_pull_secret(
        self, tmp_path: Path, full: list[str]
    ):
        calls = ok(tmp_path, *full, env=CUSTOMER_ENV)
        found = installs(calls)
        assert sorted(found) == sorted([
            *PULL_SECRET_KEYS,
            *PULL_SECRET_LISTS,
            "kserve-crd",
        ])
        for release, key in PULL_SECRET_KEYS.items():
            assert set_values(found[release])[f"{key}[0].name"] == SECRET, release
        for release, key in PULL_SECRET_LISTS.items():
            assert set_values(found[release])[f"{key}[0]"] == SECRET, release
        checked = [c.split()[5] for c in calls if c.startswith("kubectl get secret")]
        assert checked == [*_LOCAL_SECRET_NS, "fangorn-mlops"]

    @pytest.mark.parametrize("ns", ["fangorn-infrastructure", "fangorn-auth"])
    def test_the_lite_profile_still_needs_the_secret_where_the_forks_operators_run(
        self, tmp_path: Path, lite: list[str], ns: str
    ):
        result, calls = run_install_operators(
            tmp_path, *lite, env={**CUSTOMER_ENV, "MISSING_SECRET_NS": ns}
        )
        assert result.returncode != 0
        assert f"does not exist in namespace {ns}" in result.stderr
        assert not [c for c in calls if c.startswith("helm")], calls

    def test_with_mlops_the_secret_must_exist_where_predictors_run(
        self, tmp_path: Path, full: list[str]
    ):
        result, _ = run_install_operators(
            tmp_path, *full, env={**CUSTOMER_ENV, "MISSING_SECRET_NS": "fangorn-mlops"}
        )
        assert result.returncode != 0
        assert "does not exist in namespace fangorn-mlops" in result.stderr

    def test_nodes_that_pull_themselves_need_no_pull_secret(self, tmp_path: Path):
        """registries.yaml on the nodes: imageRegistry alone, no secret anywhere."""
        values = site_values(
            tmp_path,
            "gateway:\n  hostname: x\n",
            global_yaml=f"global:\n  imageRegistry: {PREFIX}\n",
        )
        calls = ok(tmp_path, *values, env=CUSTOMER_ENV)
        assert not [c for c in calls if "ullSecrets" in c or "get secret" in c]
        assert installs(calls)["envoy-gateway"][0] == f"{CHART_REPO}/gateway-helm"


class TestMakeDevRunsTheSameCode:
    """A cluster of your own is make dev's path on its own values files."""

    def test_passing_make_devs_files_changes_no_call(self, tmp_path: Path):
        local = [
            arg
            for path in (
                COMPONENTS,
                INFRA / "clusters" / "local" / "values.yaml",
            )
            for arg in ("--values", str(path))
        ]
        assert ok(tmp_path, *local, env=CUSTOMER_ENV) == ok(tmp_path, env=LOCAL_ENV)

    def test_the_customers_files_differ_only_in_registry_and_secret(
        self, tmp_path: Path, full: list[str]
    ):
        no_registry = site_values(
            tmp_path / "public",
            (tmp_path / "site" / "fangorn.values.yaml").read_text(),
            global_yaml="{}\n",
        )
        public = ok(tmp_path, *no_registry, env=CUSTOMER_ENV)
        private = ok(tmp_path, *full, env=CUSTOMER_ENV)
        assert set(installs(public)) == set(installs(private))
        assert not [c for c in public if PREFIX in c or SECRET in c]


class TestFeaturesFollowTheValuesFiles:
    def test_later_files_win_as_with_helm(self, tmp_path: Path):
        on = site_file(tmp_path, "on.yaml", "features:\n  mlops: {enabled: true}\n")
        off = site_file(
            tmp_path, "off.yaml", "features:\n  mlops:\n    enabled: false\n"
        )
        calls = ok(
            tmp_path,
            *("--values", str(COMPONENTS), "--values", str(on), "--values", str(off)),
            env=CUSTOMER_ENV,
        )
        assert "kserve" not in installs(calls)

    def test_an_absent_feature_is_on_and_absent_flink_and_spark_are_off(
        self, tmp_path: Path
    ):
        bare = site_file(tmp_path, "bare.yaml", "gateway:\n  hostname: x\n")
        found = installs(ok(tmp_path, "--values", str(bare), env=CUSTOMER_ENV))
        assert {"cert-manager", "kserve", "kserve-runtime-configs"} <= set(found)
        assert not {"flink-kubernetes-operator", "spark-operator"} & set(found)

    def test_only_the_first_document_counts_as_with_helm(self, tmp_path: Path):
        two = site_file(
            tmp_path,
            "two.yaml",
            "features:\n  mlops: {enabled: false}\n---\nfeatures:\n  mlops: {enabled: true}\n",
        )
        assert "kserve" not in installs(
            ok(tmp_path, "--values", str(two), env=CUSTOMER_ENV)
        )

    @pytest.mark.parametrize(
        ("text", "key"),
        [
            ("features:\n  mlops: {enabled: 'false'}\n", "features.mlops.enabled"),
            (
                "features:\n  streaming: {enabled: yes please}\n",
                "features.streaming.enabled",
            ),
            (
                "features:\n  streaming: {enabled: true}\nflinkStreaming:\n  enabled: 1\n",
                "flinkStreaming.enabled",
            ),
        ],
    )
    def test_a_switch_that_is_not_a_boolean_is_refused_by_name(
        self, tmp_path: Path, text: str, key: str
    ):
        bad = site_file(tmp_path, "bad.yaml", text)
        result, calls = run_install_operators(
            tmp_path, "--values", str(bad), env=CUSTOMER_ENV
        )
        assert result.returncode != 0
        assert f"{key} must be true or false" in result.stderr
        assert not [c for c in calls if c.startswith("helm")]

    def test_spark_watches_the_platform_namespace_on_every_cluster(
        self, tmp_path: Path, full: list[str]
    ):
        spark = set_values(
            installs(ok(tmp_path, *full, env=CUSTOMER_ENV))["spark-operator"]
        )
        assert spark["spark.jobNamespaces[0]"] == "fangorn-platform"


class TestInstallShLayoutIsReadBack:
    """`install.sh <env> --registry R`, then `global.imageRegistry: R/fangorn-<env>`."""

    @pytest.fixture
    def pushed(self, tmp_path: Path, charts_dir: Path) -> tuple[set[str], set[str]]:
        """What install.sh pushes from an operators bundle: image refs, chart refs."""
        rows = [
            line.split("|")
            for line in (INFRA / "operator-images.manifest").read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        files: dict[str, bytes] = {}
        shipped = {}
        for name, _source, _tag, repo in rows:
            # bundle.sh ships each image under its ship tag.
            tag = SHIP[name]
            shipped[name] = {"tag": tag, "ecr_repo": repo}
            index = {
                "manifests": [
                    {"annotations": {"org.opencontainers.image.ref.name": tag}}
                ]
            }
            files[f"images/{name}/index.json"] = json.dumps(index).encode()
        files["manifest.json"] = json.dumps({"images": shipped}).encode()
        for tgz in charts_dir.iterdir():
            files[f"charts/{tgz.name}"] = tgz.read_bytes()
        bundles = tmp_path / "bundles"
        bundles.mkdir()
        make_tgz(bundles / "fangorn-operators-1.0.tar.gz", files)

        log = tmp_path / "install-calls.txt"
        log.write_text("")
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(INSTALL_SH), ENV, "operators", "--bundle-dir", str(bundles)]
            + ["--registry", REGISTRY],
            input="",
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bin_dir(tmp_path)}:{SYSTEM_PATH}",
                "HOME": str(tmp_path),
                "CALLS": str(log),
            },
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        refs, charts = set(), set()
        for call in log.read_text().splitlines():
            words = call.split()
            if words[0] == "skopeo":
                refs.add(words[-1].removeprefix("docker://"))
            if words[:2] == ["helm", "push"]:
                chart = Path(words[2]).name.removesuffix(".tgz")
                name = next(n for n in CHART_VERSIONS if chart == chart_file(n)[:-4])
                charts.add(f"{words[3]}/{name}")
        assert refs and charts
        return refs, charts

    def test_images_and_charts_resolve_to_what_install_sh_pushed(
        self, tmp_path: Path, full: list[str], pushed: tuple[set[str], set[str]]
    ):
        refs, charts = pushed
        calls = ok(tmp_path, *full, env=CUSTOMER_ENV)
        repos = {ref.rsplit(":", 1)[0] for ref in refs}
        checked = 0
        for release, args in installs(calls).items():
            assert _from_the_pull(calls, release, args) in charts, release
            for key, image in images(set_values(args)).items():
                assert image in (refs if is_tagged(image) else repos), (release, key)
                checked += 1
        assert checked >= 18
        pulled = [c.split()[2] for c in calls if c.startswith("helm pull")]
        assert pulled and set(pulled) <= charts


class TestTraefik:
    """k3s's bundled Traefik holds 80 and 443 and puts its own Gateway API CRDs
    back on k3s upgrades. Every k3s, make dev's or your own, is warned with the
    fix and installs on."""

    @pytest.mark.parametrize("own", [True, False], ids=["own-cluster", "make-dev"])
    def test_every_k3s_with_traefik_is_warned_and_installs(
        self, tmp_path: Path, lite: list[str], own: bool
    ):
        args = lite if own else []
        result, calls = run_install_operators(
            tmp_path, *args, env={**LOCAL_ENV, "K3S_TRAEFIK": "present"}
        )
        assert result.returncode == 0, result.stderr
        warning = " ".join(
            line.strip() for line in result.stderr.splitlines() if line.strip()
        )
        assert "ports 80 and 443" in warning
        assert "stays <pending>" in warning
        assert "--disable=traefik" in warning
        assert "disable: [traefik]" in warning
        assert "envoy-gateway" in installs(calls)

    def test_a_k3s_still_removing_traefik_is_warned(self, tmp_path: Path):
        result, _ = run_install_operators(
            tmp_path, env={**LOCAL_ENV, "K3S_TRAEFIK": "removing"}
        )
        assert result.returncode == 0, result.stderr
        assert "still removing Traefik" in result.stderr

    def test_a_failing_probe_does_not_stop_the_install(self, tmp_path: Path):
        result, _ = run_install_operators(
            tmp_path, env={**LOCAL_ENV, "K3S_TRAEFIK": "broken"}
        )
        assert result.returncode == 0, result.stderr

    def test_eks_does_not_look_for_traefik(self, tmp_path: Path):
        calls = ok(tmp_path, env={**AWS_ENV, "K3S_TRAEFIK": "present"})
        assert _TRAEFIK_PROBE not in calls


class TestRefusals:
    def test_a_missing_pull_secret_stops_before_anything_is_installed(
        self, tmp_path: Path, lite: list[str]
    ):
        result, calls = run_install_operators(
            tmp_path,
            *lite,
            env={**CUSTOMER_ENV, "MISSING_SECRET_NS": "fangorn-gateway"},
        )
        assert result.returncode != 0
        assert "does not exist in namespace fangorn-gateway" in result.stderr
        assert (
            "kubectl create namespace fangorn-gateway --dry-run=client -o yaml"
            " | kubectl apply -f -"
        ) in result.stderr
        assert not [c for c in calls if c.startswith(("helm", "kubectl apply"))], calls

    def test_an_unreachable_cluster_is_not_reported_as_a_missing_secret(
        self, tmp_path: Path, lite: list[str]
    ):
        result, _ = run_install_operators(
            tmp_path, *lite, env={**CUSTOMER_ENV, "UNREACHABLE": "1"}
        )
        assert result.returncode != 0
        assert "Unable to connect to the server" in result.stderr
        assert "does not exist" not in result.stderr

    @pytest.mark.parametrize(
        ("error", "hinted"),
        [
            (
                "compilation failed: <input>:1:18: undeclared reference to 'format'",
                True,
            ),
            ('customresourcedefinitions is forbidden: User "u" cannot patch', False),
        ],
    )
    def test_an_apply_error_is_shown_with_the_version_hint_only_for_cel_format(
        self, tmp_path: Path, lite: list[str], error: str, hinted: bool
    ):
        result, _ = run_install_operators(
            tmp_path,
            *lite,
            env={
                **CUSTOMER_ENV,
                "FAIL_APPLY": "crds.yaml",
                "APPLY_ERROR": error,
            },
        )
        assert result.returncode != 0
        assert error in result.stderr
        assert ("need Kubernetes 1.32 or newer" in result.stderr) == hinted

    @pytest.mark.parametrize(
        ("args", "env", "message"),
        [
            (
                ["--charts", "https://charts.example.com"],
                CUSTOMER_ENV,
                "a directory or an oci://",
            ),
            (["--charts", "/no/such/dir"], CUSTOMER_ENV, "is not a directory"),
            (["--values", "/no/such/file.yaml"], CUSTOMER_ENV, "does not exist"),
            (["--registry", "oci://registry.example.com"], CUSTOMER_ENV, "host[/path]"),
            (
                ["--registry", "https://registry.example.com"],
                CUSTOMER_ENV,
                "host[/path]",
            ),
            (["--registry"], CUSTOMER_ENV, "--registry needs a value"),
            (["--registy", REGISTRY], CUSTOMER_ENV, "unknown argument '--registy'"),
            (["--registry", REGISTRY], AWS_ENV, "EKS installs from its own ECR"),
        ],
    )
    def test_a_bad_option_is_refused_before_any_call(
        self, tmp_path: Path, args: list[str], env: dict[str, str], message: str
    ):
        result, calls = run_install_operators(tmp_path, *args, env=env)
        assert result.returncode != 0
        assert message in result.stderr
        assert calls == []

    @pytest.mark.parametrize(
        ("global_yaml", "message"),
        [
            (
                "global:\n  imageRegistry: oci://registry.example.com\n",
                "host[/path]",
            ),
            (
                "global:\n  imageRegistry: [registry.example.com]\n",
                "global.imageRegistry must be a string",
            ),
            (
                "global:\n  imagePullSecrets:\n    - name: {a: b}\n",
                "global.imagePullSecrets[0].name must be a string",
            ),
        ],
    )
    def test_a_bad_registry_value_is_refused_by_name(
        self, tmp_path: Path, global_yaml: str, message: str
    ):
        values = site_values(tmp_path, "{}\n", global_yaml=global_yaml)
        result, calls = run_install_operators(tmp_path, *values, env=CUSTOMER_ENV)
        assert result.returncode != 0
        assert message in result.stderr
        assert calls == []


class TestTheDefaultPaths:
    """Without a registry in the values, make dev pulls public charts and EKS its
    ECR's."""

    def test_local_takes_each_public_chart_from_the_manifest(self, tmp_path: Path):
        """bundle.sh and mirror-charts.sh read operator-charts.manifest, so a chart
        that moves upstream moves for make dev too."""
        tree = tmp_path / "infrastructure"
        shutil.copytree(
            INFRA,
            tree,
            ignore=shutil.ignore_patterns("aws", "docker", "tests", "__pycache__"),
        )
        manifest = tree / "operator-charts.manifest"
        moved = "oci://mirror.example.com/jetstack/cert-manager"
        manifest.write_text(
            manifest.read_text().replace(
                "oci://quay.io/jetstack/charts/cert-manager", moved
            )
        )
        result, calls = run_install_operators(
            tmp_path, env=LOCAL_ENV, script=tree / "scripts" / "install-operators.sh"
        )
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr
        assert installs(calls)["cert-manager"][0] == moved

    def test_eks_reads_every_chart_and_image_from_its_own_ecr(self, tmp_path: Path):
        calls = ok(tmp_path, env=AWS_ENV)
        found = installs(calls)
        assert f"helm registry login --username AWS --password-stdin {ECR}" in calls
        assert {"external-dns", "metrics-server", "spark-operator"} <= set(found)
        prefix = f"{ECR}/fangorn-integ"
        assert _eks_crd_calls(f"oci://{prefix}-helm")[0] in calls
        assert set(EVERY_PROFILE) <= set(found)
        for release, args in found.items():
            assert _from_the_pull(calls, release, args).startswith(
                f"oci://{prefix}-helm/"
            ), release
            for key, image in images(set_values(args)).items():
                assert image == prefix or image.startswith(f"{prefix}/"), (release, key)
        assert not [c for c in calls if "ullSecrets" in c or "kubectl get secret" in c]
        assert not [c for c in calls if "github.com" in c or "helmcharts" in c]

    def test_eks_takes_the_pull_secret_on_its_own_charts_too(self, tmp_path: Path):
        found = installs(ok(tmp_path, "--pull-secret", SECRET, env=AWS_ENV))
        for release, key in {
            "external-secrets": "global.imagePullSecrets",
            "external-dns": "imagePullSecrets",
            "metrics-server": "imagePullSecrets",
        }.items():
            assert set_values(found[release])[f"{key}[0].name"] == SECRET, release

    def test_eks_mirrors_nothing_and_checks_ecr_only_through_verify_ecr_mirror(
        self, tmp_path: Path
    ):
        """deploy-aws.sh's mirror phase mirrors, once per deploy. The fork's
        verify-ecr-mirror.sh pre-check reads ECR (one describe-images per
        repository, with its --query) and refuses an incomplete mirror; the
        install itself never pushes."""
        calls = ok(tmp_path, env=AWS_ENV)
        reads = [c for c in calls if c.startswith("aws ecr describe-images")]
        assert reads
        assert all("--query imageDetails[].imageTags[]" in c for c in reads), reads
        assert not [
            c for c in calls if c.startswith(("skopeo ", "docker ", "helm push"))
        ]

    def test_eks_refuses_an_incomplete_mirror_before_installing(self, tmp_path: Path):
        result, calls = run_install_operators(
            tmp_path,
            env={**AWS_ENV, "ECR_NO_REPO": "fluent/fluent-operator/fluent-operator"},
        )
        assert result.returncode != 0
        assert "fangorn-integ/fluent/fluent-operator/fluent-operator" in result.stderr
        assert not [c for c in calls if c.startswith("helm upgrade")], calls

    def test_local_takes_the_crds_from_the_public_chart(self, tmp_path: Path):
        calls = ok(tmp_path, env=LOCAL_ENV)
        found = installs(calls)
        assert found["envoy-gateway"][0] == "oci://docker.io/envoyproxy/gateway-helm"
        assert _local_crd_calls("oci://docker.io/envoyproxy")[0] in calls
        assert "cert-manager" in found
        assert not [c for c in calls if c.startswith("aws ") or "github.com" in c]
        # Only the OpenTelemetry Operator's default collector image, which its
        # chart refuses empty (the public core image the observability chart
        # runs), and KServe's kube-rbac-proxy, whose chart default is too old.
        overridden = {
            image
            for args in found.values()
            for image in images(set_values(args)).values()
        }
        rbac_proxy = V["KUBE_RBAC_PROXY_IMAGE_VERSION"]
        assert overridden == {
            "docker.io/otel/opentelemetry-collector"
            f":{V['OTEL_COLLECTOR_IMAGE_VERSION']}",
            f"quay.io/brancz/kube-rbac-proxy:{rbac_proxy}",
        }

    def test_a_lite_eks_environment_keeps_cert_manager_and_skips_kserve(
        self, tmp_path: Path
    ):
        """Upstream skips cert-manager without mlops; the fork's OpenTelemetry
        Operator takes its webhook certificate from it in every profile."""
        found = installs(ok(tmp_path, env={**AWS_ENV, "TARGET": "template"}))
        assert set(EVERY_PROFILE) <= set(found)
        assert not {"kserve", "kserve-crd", "kserve-runtime-configs"} & set(found)

    def test_eks_without_the_in_cluster_keycloak_skips_cnpg_keycloak_and_valkey(
        self, tmp_path: Path
    ):
        result, calls = run_install_operators(tmp_path, env=AWS_ENV)
        assert result.returncode == 0, result.stderr
        assert not {*IN_CLUSTER_AUTH, *LOCAL_ONLY} & set(installs(calls))
        assert "Skipping Keycloak Operator" in result.stdout
        assert "Skipping Valkey Operator" in result.stdout

    def test_eks_with_the_in_cluster_keycloak_takes_cnpg_and_keycloak_from_ecr(
        self, tmp_path: Path
    ):
        env = {
            **AWS_ENV,
            "AUTH_PROVIDER": "keycloak",
            "KEYCLOAK_URL": "http://keycloak.fangorn-auth.svc.cluster.local:8080",
        }
        calls = ok(tmp_path, "--pull-secret", SECRET, env=env)
        found = installs(calls)
        prefix = f"{ECR}/fangorn-integ"
        assert found["cloudnative-pg"][0] == f"oci://{prefix}-helm/cloudnative-pg"
        cnpg = set_values(found["cloudnative-pg"])
        assert cnpg["image.repository"] == f"{prefix}/cloudnative-pg/cloudnative-pg"
        assert cnpg["imagePullSecrets[0].name"] == SECRET
        assert "valkey-operator" not in found
        assert (
            "kubectl rollout status deploy/keycloak-operator -n fangorn-auth --timeout=300s"
            in calls
        )
        assert "kubectl get secret fangorn-pull -n fangorn-auth -o name" in calls

    @pytest.mark.parametrize(
        ("env", "crds"),
        [(LOCAL_ENV, "<tmp>/crds.yaml"), (AWS_ENV, f"{_EG_CRDS}/gatewayapi-crds.yaml")],
    )
    def test_a_missing_crd_is_applied_once_more_from_the_chart(
        self, tmp_path: Path, env: dict[str, str], crds: str
    ):
        calls = ok(tmp_path, env={**env, "WAIT_FAIL_ONCE": "gatewayclasses"})
        applies = [c for c in calls if c.endswith(f"-f {crds}")]
        assert len(applies) == 2

    def test_local_keeps_gateway_apis_standard_channel(self, tmp_path: Path):
        """make dev's k3s and Traefik hold the standard channel, and Gateway API's
        safe-upgrades policy refuses experimental CRDs over standard ones."""
        calls = ok(tmp_path, env=LOCAL_ENV)
        crds = _local_crd_calls("oci://docker.io/envoyproxy")
        at = calls.index(crds[0])
        assert calls[at : at + len(crds)] == crds
        assert not [c for c in calls if "gatewayapi-crds.yaml" in c], calls

    def test_eks_keeps_the_envoy_gateway_charts_own_crds(self, tmp_path: Path):
        prefix = f"{ECR}/fangorn-integ"
        calls = ok(tmp_path, env=AWS_ENV)
        crds = _eks_crd_calls(f"oci://{prefix}-helm")
        at = calls.index(crds[0])
        assert calls[at : at + len(crds)] == crds
        # verify-ecr-mirror.sh checks every chart row, gateway-crds-helm's too.
        assert not [
            c
            for c in calls
            if "gateway-crds-helm" in c and not c.startswith("aws ecr describe-images")
        ], calls


def _keycloak_files(tmp_path: Path) -> Path:
    """An operators bundle's files/: what keycloak-operator.sh would download."""
    files = tmp_path / "operators" / "files" / "keycloak-operator"
    files.mkdir(parents=True)
    for line in (INFRA / "operator-files.manifest").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name = line.split("|", 1)[0]
            (files.parent / name).write_text(
                f"app.kubernetes.io/version: {V['KEYCLOAK_OPERATOR_VERSION']}\n"
            )
    return files.parent


def _keycloak_env_probe(tmp_path: Path) -> Path:
    """A copy of the scripts whose keycloak-operator.sh records the IMAGE_PREFIX
    and PULL_SECRET it is run with."""
    tree = tmp_path / "infrastructure"
    shutil.copytree(
        INFRA,
        tree,
        ignore=shutil.ignore_patterns("aws", "docker", "tests", "__pycache__"),
    )
    (tree / "scripts" / "keycloak-operator.sh").write_text(
        "#!/usr/bin/env bash\n"
        'printf "IMAGE_PREFIX=%s\\nPULL_SECRET=%s\\n" "$IMAGE_PREFIX" "$PULL_SECRET"'
        ' > "$KEYCLOAK_ENV_LOG"\n'
    )
    return tree / "scripts" / "install-operators.sh"

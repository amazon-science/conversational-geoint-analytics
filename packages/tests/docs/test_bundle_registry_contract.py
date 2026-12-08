"""A bundle loaded with `install.sh --registry` deploys with the documented values.

docs/deployment/own-cluster.md gives the one values file (`site/global.yaml`,
written with its step 1 settings) that points every chart at a registry
`install.sh` loaded. This
builds a bundle named as bundle.sh names it, runs `install.sh --dry-run` on it to
collect every reference it pushes, packages the charts as bundle.sh does,
renders them with the documented values and no tag set, and asserts that every
image reference, repository and tag, is one install.sh pushed.

In the fork that includes the images its custom resources name rather than a
pod spec: the Keycloak CR, the CloudNativePG Clusters (`imageName`), the
ValkeyCluster, and the observability chart's OpenTelemetryCollector, Grafana and
FluentBit CRs. With no tag set, each chart derives them from
`global.imageRegistry` and its copies of the pins (sync-derived-versions.py).

install.sh needs bash 4 or later (mapfile and associative arrays), so the test
skips on the bash 3.2 macOS ships; CI's Linux image runs it.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import tarfile
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.helm.render_invariants import (
    OBSERVABILITY_API_VERSIONS,
    images,
    render,
)
from packages.infrastructure.scripts.tests._install_operators_harness import (
    ship_tags,
)
from packages.tests.docs import own_cluster_page

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA = REPO_ROOT / "packages/infrastructure"
INSTALL_SH = INFRA / "scripts/install.sh"
BUNDLE_SH = INFRA / "scripts/bundle.sh"
FIRST_PARTY_IMAGES = INFRA / "first-party-images.env"
OPERATOR_IMAGES = INFRA / "operator-images.manifest"
COMPONENTS = INFRA / "config/components.yaml"

BUNDLE_VERSION = "1.2.3"
# The fork's fangorn-data (upstream's fangorn-dev) is the evaluation database
# own-cluster.md installs: a CloudNativePG Cluster and a ValkeyCluster.
CHARTS = ("fangorn", "auth", "observability", "gateway", "fangorn-data")

# Switches that render every image the fangorn chart can pull: the MLOps and
# streaming subsystems and db-init (PostgreSQL, dbmate, kubectl). The fork's
# fangorn chart runs no Valkey of its own; LiteLLM and Ollama are switched on.
_EVERY_FANGORN_IMAGE = {
    "features": {"mlops": {"enabled": True}, "streaming": {"enabled": True}},
    "mlops": {"enabled": True},
    "sparkCompaction": {"enabled": True, "tables": "db.t"},
    "litellm": {"enabled": True, "config": "model_list: []"},
    "ollama": {"enabled": True},
    "dbInit": {"enabled": True},
    "database": {"host": "db", "superuserSecretName": "s", "iamAuth": True},
    "objectStorage": {"bucket": "bucket"},
}


def _bash_major() -> int:
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", "echo ${BASH_VERSINFO[0]}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return int(out.stdout.strip() or 0)


pytestmark = pytest.mark.skipif(
    _bash_major() < 4,
    reason="install.sh needs bash 4 or later (mapfile); this bash is older",
)


def _documented() -> tuple[str, str, dict]:
    """The page's env and registry, and its site/global.yaml, as its step 1
    settings and its heredoc write them."""
    settings = own_cluster_page.settings()
    _quoted, body = own_cluster_page.heredocs()["site/global.yaml"]
    shared = yaml.safe_load(own_cluster_page.expand(body, settings))
    return settings["ENV_NAME"], settings["REGISTRY"], shared


def _write_bundle(bundle_dir: Path) -> None:
    """Bundle files as bundle.sh names them: one image tarball per first-party
    image and target, and an operators bundle carrying the manifest install.sh
    reads (`images.<name>.ecr_repo`) and an OCI layout per image. The contents
    are empty: a dry run only reads names, the manifest and the OCI tags."""
    images = FIRST_PARTY_IMAGES.read_text()
    for name, targets in re.findall(r"^IMAGE_([A-Z]+)_TARGETS=(\S+)", images, re.M):
        for target in targets.split(","):
            (
                bundle_dir / f"fangorn-{name.lower()}-{target}-{BUNDLE_VERSION}.tar.gz"
            ).touch()

    # bundle.sh stages each image under its ship tag: the upstream tag, or for
    # an image Fangorn rebuilds, that plus a hash of its build inputs.
    tags = ship_tags()
    staging = bundle_dir / "operators"
    manifest = {"images": {}}
    for line in OPERATOR_IMAGES.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, _, _, ecr_repo = line.split("|")
        tag = tags[name]
        manifest["images"][name] = {"tag": tag, "ecr_repo": ecr_repo}
        index = {
            "manifests": [{"annotations": {"org.opencontainers.image.ref.name": tag}}]
        }
        (staging / "images" / name).mkdir(parents=True)
        (staging / "images" / name / "index.json").write_text(json.dumps(index))
    (staging / "manifest.json").write_text(json.dumps(manifest))
    with tarfile.open(
        bundle_dir / f"fangorn-operators-{BUNDLE_VERSION}.tar.gz", "w:gz"
    ) as tar:
        for child in staging.iterdir():
            tar.add(child, arcname=child.name)


@pytest.fixture(scope="module")
def pushed(tmp_path_factory: pytest.TempPathFactory) -> set[str]:
    """Every image reference `install.sh --registry` pushes for the bundle."""
    env, registry, _ = _documented()
    bundle_dir = tmp_path_factory.mktemp("bundle")
    _write_bundle(bundle_dir)
    result = subprocess.run(  # nosec B603 B607
        [
            "bash",
            str(INSTALL_SH),
            env,
            "images",
            "operators",
            "--bundle-dir",
            str(bundle_dir),
            "--registry",
            registry,
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    refs = set(re.findall(r"\[dry-run\] docker push (\S+)", result.stdout))
    refs |= set(re.findall(r"\[dry-run\] skopeo copy .* docker://(\S+)", result.stdout))
    assert refs, result.stdout
    return refs


@pytest.fixture(scope="module")
def bundled_charts(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """The charts packaged as bundle.sh packages them."""
    command = (
        'helm package "$helm_dir/$chart" --version "$VERSION" --app-version "$VERSION"'
    )
    assert command in BUNDLE_SH.read_text(), "bundle.sh packages its charts differently"
    charts = {}
    for chart in CHARTS:
        out = tmp_path_factory.mktemp(chart)
        subprocess.run(  # nosec B603 B607
            [
                "helm",
                "package",
                str(INFRA / "helm" / chart),
                "--version",
                BUNDLE_VERSION,
                "--app-version",
                BUNDLE_VERSION,
                "-d",
                str(out),
            ],
            capture_output=True,
            check=True,
            timeout=60,
        )
        (charts[chart],) = out.glob("*.tgz")
    return charts


def _render(chart: Path, *values: dict, base: tuple[Path, ...] = ()) -> list[dict]:
    files = []
    for index, value in enumerate(values):
        path = chart.parent / f"{chart.stem}-values-{index}.yaml"
        path.write_text(yaml.safe_dump(value))
        files.append(path)
    # The observability chart's collector, Grafana and Fluent Bit are custom
    # resources it renders only where their operators serve the API, as on a
    # cluster install-operators.sh has run on.
    return render(
        chart,
        [*base, *files],
        release="release",
        api_versions=OBSERVABILITY_API_VERSIONS,
    )


def _customer_renders(charts: dict[str, Path]) -> dict[str, list[dict]]:
    _, _, shared = _documented()
    return {
        "fangorn": _render(
            charts["fangorn"], shared, _EVERY_FANGORN_IMAGE, base=(COMPONENTS,)
        ),
        # The one value own-cluster.md's step 8 sets on the auth chart.
        "auth": _render(
            charts["auth"], shared, {"keycloak": {"hostname": "http://localhost:8080"}}
        ),
        "fangorn-data": _render(charts["fangorn-data"], shared),
        "observability": _render(charts["observability"], shared),
        # The fork's FluentBit CR ships to CloudWatch Logs on track aws, which
        # needs the region and environment helm-deploy-observability.sh sets.
        "observability aws": _render(
            charts["observability"],
            shared,
            {"track": "aws", "aws": {"region": "us-east-1", "environment": "acme"}},
        ),
        "gateway": _render(charts["gateway"], shared),
    }


class TestTheDocumentedValuesPullOnlyWhatInstallShPushed:
    def test_every_image_is_one_install_sh_pushed(
        self, bundled_charts: dict[str, Path], pushed: set[str]
    ) -> None:
        unpushed = {
            chart: sorted(images(docs) - pushed)
            for chart, docs in _customer_renders(bundled_charts).items()
        }
        assert unpushed == {chart: [] for chart in unpushed}

    def test_the_renders_reach_every_kind_of_image(
        self, bundled_charts: dict[str, Path]
    ) -> None:
        """First-party, third-party, Keycloak and Envoy, so the check above is
        not vacuous."""
        _, _, shared = _documented()
        registry = shared["global"]["imageRegistry"]
        rendered = set().union(*map(images, _customer_renders(bundled_charts).values()))
        for name in ("python", "ui", "predictor", "spark"):
            assert f"{registry}-{name}:{BUNDLE_VERSION}" in rendered, name
        for path in (
            "keycloak/keycloak",
            "library/postgres",
            "grafana/grafana",
            "aws-observability/aws-otel-collector",
            "envoyproxy/envoy",
            # The fork's custom resources.
            "cloudnative-pg/postgresql",
            "valkey/valkey",
            "otel/opentelemetry-collector",
            "fluent/fluent-operator/fluent-bit",
        ):
            assert any(i.startswith(f"{registry}/{path}:") for i in rendered), path

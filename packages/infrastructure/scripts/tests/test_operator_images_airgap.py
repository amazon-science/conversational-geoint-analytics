"""Every bundled operator chart must have its images shipped AND pinned to ECR.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

A Helm chart carries only *references* to its container images. Bundling the
chart is therefore not enough for an air-gapped install: unless the image is also
mirrored into the environment's ECR *and* the install overrides the chart's image
key to point there, the chart pulls from quay.io / ghcr.io / registry.k8s.io at
install time and the deploy fails in a region with no egress.

That gap shipped silently for cert-manager, external-secrets, external-dns and
metrics-server — their charts were in the bundle, their images were not in
operator-images.manifest, and install-operators.sh never redirected them. Only
Envoy Gateway and KServe were wired correctly. These tests pin both halves of
the contract so a newly added operator can't reintroduce it.

The check is deliberately structural (manifest rows + `--set` presence) rather
than a live `helm template`: it must pass in CI with no network.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import tarfile
from pathlib import Path

import pytest

_INFRA_DIR = Path(__file__).resolve().parents[2]
_IMAGES_MANIFEST = _INFRA_DIR / "operator-images.manifest"
_CHARTS_MANIFEST = _INFRA_DIR / "operator-charts.manifest"
_INSTALL_OPERATORS = _INFRA_DIR / "scripts" / "install-operators.sh"
_FILES_MANIFEST = _INFRA_DIR / "operator-files.manifest"
_KEYCLOAK_OPERATOR = _INFRA_DIR / "scripts" / "keycloak-operator.sh"
_BUNDLE = _INFRA_DIR / "scripts" / "bundle.sh"
_INSTALL = _INFRA_DIR / "scripts" / "install.sh"

# Charts whose images must be mirrored + pinned, mapped to the manifest image
# names that cover them. A chart absent from this map is one nobody has checked.
#
# Excluded by design:
#   gateway-helm  — images pinned via global.images.envoyGateway/envoyProxy
#                   (envoy-gateway / envoy-proxy rows), asserted separately.
#   kserve-*      — pinned via the kserve.* keys (kserve-* rows).
_CHART_IMAGE_EXPECTATIONS = {
    "cert-manager": [
        "cert-manager-controller",
        "cert-manager-webhook",
        "cert-manager-cainjector",
        "cert-manager-startupapicheck",
    ],
    "external-secrets": ["external-secrets"],
    "external-dns": ["external-dns"],
    "metrics-server": ["metrics-server"],
    # Always installed locally; on AWS only for an environment running the
    # in-cluster Keycloak (auth_in_cluster_keycloak), from the ECR mirror.
    "cloudnative-pg": ["cloudnative-pg"],
    # Local only (AWS runs ElastiCache Serverless), so nothing redirects it at
    # ECR; the rows exist so a bundle carries the chart's image with the chart.
    "valkey-operator": ["valkey-operator"],
    # The operator, plus the collector images it runs: the core image is its
    # default collectorImage (and the local CR's), ADOT the AWS CR's spec.image.
    "opentelemetry-operator": [
        "opentelemetry-operator",
        "otel-collector",
        "adot-collector",
    ],
    # The operator, plus the Grafana image the observability chart's Grafana CR
    # names in spec.version (the operator runs exactly that ref). No plugin
    # images: no CR lists spec.plugins, so the operator downloads none.
    "grafana-operator": ["grafana-operator", "grafana"],
    # The operator, plus the Fluent Bit image the observability chart's FluentBit
    # CR names in spec.image (the chart's own fluentbit.enable is off, so it
    # renders no other image).
    "fluent-operator": ["fluent-operator", "fluent-bit"],
}

# First-party charts that pull third-party images, and the manifest rows covering
# them. The auth chart's own defaults are quay.io / Docker Hub, so an air-gapped
# deploy needs these mirrored AND helm-deploy-auth.sh redirecting the chart at
# the mirror (asserted in test_helm_deploy_auth.py).
_FIRST_PARTY_CHART_IMAGES = {
    # Keycloak, and its database: a CNPG Cluster (operand postgresql.imageName).
    "auth (keycloak)": ["keycloak", "cnpg-postgresql"],
    # The CNPG Cluster's operand image (postgresql.imageName).
    "fangorn-data (cloudnative-pg cluster)": ["cnpg-postgresql"],
    # The ValkeyCluster's server image (valkey.image); its exporter is disabled.
    "fangorn-data (valkey cluster)": ["valkey"],
}


def _manifest_rows(path: Path) -> list[list[str]]:
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        rows.append(line.split("|"))
    return rows


def _image_names() -> set[str]:
    return {r[0] for r in _manifest_rows(_IMAGES_MANIFEST)}


def _chart_names() -> set[str]:
    return {r[0] for r in _manifest_rows(_CHARTS_MANIFEST)}


class TestOperatorImagesAreBundled:
    @pytest.mark.parametrize(
        ("chart", "images"), sorted(_CHART_IMAGE_EXPECTATIONS.items())
    )
    def test_chart_images_are_in_the_image_manifest(self, chart, images):
        """Each chart's images ship in the bundle (and get an ECR repo from CDK)."""
        have = _image_names()
        for image in images:
            assert image in have, (
                f"chart '{chart}' is bundled but its image '{image}' is not in "
                f"operator-images.manifest — the chart would pull it from the "
                f"public internet at install time, which fails air-gapped "
                f"(and CDK would not create an ECR repo for it)"
            )

    @pytest.mark.parametrize(
        ("chart", "images"), sorted(_FIRST_PARTY_CHART_IMAGES.items())
    )
    def test_first_party_chart_third_party_images_are_bundled(self, chart, images):
        """A first-party chart's third-party images must ship too."""
        have = _image_names()
        for image in images:
            assert image in have, (
                f"chart '{chart}' pulls '{image}' but it is not in "
                "operator-images.manifest — an air-gapped install has nothing to "
                "pull and no ECR repo to redirect to"
            )

    def test_every_bundled_chart_is_accounted_for(self):
        """A new operator chart must be explicitly triaged here, not forgotten.

        Guards the real failure mode: someone adds a chart, its images are never
        mirrored, and the gap is invisible until a no-egress install fails.
        """
        known = set(_CHART_IMAGE_EXPECTATIONS) | {
            "gateway-helm",  # envoy-gateway / envoy-proxy, pinned via global.images
            "gateway-crds-helm",  # CRDs only — no images
            "kserve-crd",  # CRDs only — no images
            "kserve-resources",
            "kserve-runtime-configs",
            "flink-kubernetes-operator",
            "spark-operator",
        }
        unknown = _chart_names() - known
        assert not unknown, (
            f"bundled chart(s) {sorted(unknown)} are not triaged in this test. "
            "Add each to _CHART_IMAGE_EXPECTATIONS with the images it needs "
            "(and mirror + pin them), or to the `known` set with a reason."
        )


class TestOperatorImagesArePinnedToEcr:
    """The other half: the install must redirect the chart at the ECR mirror."""

    @pytest.fixture(scope="class")
    @classmethod
    def install_script(cls) -> str:
        return _INSTALL_OPERATORS.read_text()

    @pytest.mark.parametrize(
        "image_key",
        [
            # cert-manager: one key per image.
            "image.repository",
            "webhook.image.repository",
            "cainjector.image.repository",
            "startupapicheck.image.repository",
            # external-secrets (webhook/certController are disabled but pinned).
            "certController.image.repository",
        ],
    )
    def test_image_key_is_overridden(self, install_script, image_key):
        assert f'--set "{image_key}=' in install_script, (
            f"install-operators.sh never overrides '{image_key}', so that chart "
            "component still resolves to its upstream registry"
        )

    @pytest.mark.parametrize(
        "ecr_path",
        [
            "jetstack/cert-manager-controller",
            "jetstack/cert-manager-webhook",
            "jetstack/cert-manager-cainjector",
            "jetstack/cert-manager-startupapicheck",
            "external-secrets/external-secrets",
            "external-dns/external-dns",
            "metrics-server/metrics-server",
            "cloudnative-pg/cloudnative-pg",
            "open-telemetry/opentelemetry-operator/opentelemetry-operator",
            "otel/opentelemetry-collector",
            "grafana/grafana-operator",
            "fluent/fluent-operator/fluent-operator",
        ],
    )
    def test_install_points_at_the_mirrored_repo(self, install_script, ecr_path):
        """The override target must be the ECR path the manifest mirrors to."""
        assert ecr_path in install_script, (
            f"install-operators.sh does not reference the mirrored repo "
            f"'{ecr_path}' — the image is bundled but nothing uses it"
        )

    def test_overrides_use_the_env_ecr_registry(self, install_script):
        """Pins must be per-environment, not a hardcoded account/registry.

        IMAGE_PREFIX is the environment's ECR mirror, or the --registry the
        operator named. spark-operator takes its registry in `image.registry`,
        set on the line before its repository.
        """
        lines = install_script.splitlines()
        for before, line in zip(["", *lines], lines, strict=False):
            if "image.repository=" in line and "--set" in line:
                assert (
                    "IMAGE_PREFIX" in line
                    or "_ES_IMG" in line
                    or "image.registry=${IMAGE_PREFIX}" in before
                ), f"image override does not use the resolved registry: {line.strip()}"


class TestFirstPartyChartsHaveEcrRepos:
    """Every chart bundle.sh packages needs an ECR repo from CDK.

    bundle.sh's `for chart in ...` loop packages the first-party charts and
    install.sh pushes all of them, but ecr-stack.ts created repos for only three.
    ECR does not auto-create on push, so an air-gapped load died mid-push on
    `fangorn-auth` — after the images had already gone up.

    The chart name in ECR is `fangorn` for the main chart and `fangorn-<dir>` for
    the rest (helm/gateway → fangorn-gateway).
    """

    _BUNDLE = _INFRA_DIR / "scripts" / "bundle.sh"
    _ECR_STACK = _INFRA_DIR / "aws" / "lib" / "stacks" / "ecr-stack.ts"

    def _packaged_charts(self) -> list[str]:
        """The chart dirs bundle.sh packages, as their ECR repo names."""
        for line in self._BUNDLE.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("for chart in "):
                dirs = stripped[len("for chart in ") :].split(";")[0].split()
                # helm/<dir> → ECR repo: `fangorn` stays, others get the prefix.
                return [d if d.startswith("fangorn") else f"fangorn-{d}" for d in dirs]
        pytest.fail("could not find bundle.sh's chart packaging loop")

    def test_each_packaged_chart_has_a_repo(self):
        ecr = self._ECR_STACK.read_text()
        missing = [c for c in self._packaged_charts() if f'"{c}"' not in ecr]
        assert not missing, (
            f"bundle.sh packages chart(s) {missing} but ecr-stack.ts creates no "
            "repo for them. ECR does not auto-create on push, so an air-gapped "
            "load fails mid-push after the images are already uploaded."
        )

    def test_the_check_sees_a_real_chart_list(self):
        """Non-vacuous: the parse must actually find the known charts."""
        charts = self._packaged_charts()
        assert "fangorn" in charts and "fangorn-gateway" in charts, charts


class TestManifestRowsAreWellFormed:
    def test_every_image_row_has_four_fields(self):
        """CDK's parser (operator-manifests.ts) throws on a malformed row."""
        for row in _manifest_rows(_IMAGES_MANIFEST):
            assert len(row) == 4, f"expected name|source|tag|ecr_repo, got: {row}"
            assert all(f.strip() for f in row), f"empty field in row: {row}"

    def test_image_tags_resolve_to_a_version_variable_or_literal(self):
        """A ${VAR} tag must name a var that operator-versions.env defines."""
        versions = (_INFRA_DIR / "operator-versions.env").read_text()
        for name, _src, tag, _repo in _manifest_rows(_IMAGES_MANIFEST):
            for var in re.findall(r"\$\{([A-Z0-9_]+)", tag):
                assert re.search(rf"^{var}=", versions, re.MULTILINE), (
                    f"image '{name}' uses ${{{var}}} but operator-versions.env "
                    f"never defines it — the tag would resolve empty"
                )


class TestPlainManifestOperatorsAreBundled:
    """The Keycloak Operator has no chart: its images AND its files must ship.

    keycloak-operator.sh applies upstream's kubernetes/*.yml; air-gapped it reads
    them from OPERATOR_FILES_DIR, which install.sh extracts from the operators
    bundle that bundle.sh fills from operator-files.manifest. Its images are the
    operator and the Keycloak server it deploys, both redirected to ECR.
    """

    def test_operator_and_server_images_are_in_the_manifest(self):
        rows = {r[0]: r for r in _manifest_rows(_IMAGES_MANIFEST)}
        assert rows["keycloak-operator"][1:] == [
            "quay.io/keycloak/keycloak-operator",
            "${KEYCLOAK_OPERATOR_VERSION}",
            "keycloak/keycloak-operator",
        ]
        assert rows["keycloak"][1:] == [
            "quay.io/keycloak/keycloak",
            "${KEYCLOAK_VERSION}",
            "keycloak/keycloak",
        ]

    @pytest.mark.parametrize(
        "image",
        [
            "$(image_ecr_repo keycloak-operator):${KEYCLOAK_OPERATOR_VERSION}",
            # The Keycloak rebuild, at its ship tag (image_ship_tag).
            "$(image_ecr_repo keycloak):${keycloak_tag}",
        ],
    )
    def test_the_install_points_at_the_mirrored_repos(self, image):
        """Under the image prefix (the environment's ECR on EKS, the one
        install-operators.sh passes elsewhere) at the rows' mirror paths."""
        text = _KEYCLOAK_OPERATOR.read_text()
        assert f"${{prefix}}/{image}" in text
        assert 'prefix="$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"' in text

    def test_every_file_row_is_versioned_and_named(self):
        rows = _manifest_rows(_FILES_MANIFEST)
        assert rows, "operator-files.manifest lists nothing"
        for name, url in rows:
            assert name.startswith("keycloak-operator/"), name
            assert "${KEYCLOAK_OPERATOR_VERSION}" in url, url
            assert url.endswith("/" + name.split("/", 1)[1]), (name, url)

    def test_bundle_downloads_every_file_into_files(self):
        text = _BUNDLE.read_text()
        assert 'for entry in "${FILES[@]}"; do' in text
        assert '"$staging/files/$file_name"' in text

    def test_install_extracts_the_files_for_operator_files_dir(self, tmp_path):
        """A real install.sh run on a bundle carrying files/ (k3s mode, offline)."""
        staging = tmp_path / "staging"
        payload = staging / "files" / "keycloak-operator" / "kubernetes.yml"
        payload.parent.mkdir(parents=True)
        payload.write_text("kind: Deployment\n")
        (staging / "manifest.json").write_text('{"stage": "operators", "images": {}}')
        bundles = tmp_path / "bundles"
        bundles.mkdir()
        with tarfile.open(bundles / "fangorn-operators-1.0.0.tar.gz", "w:gz") as tar:
            tar.add(staging, arcname=".")
        out = tmp_path / "out"
        r = subprocess.run(  # nosec B603 B607
            [
                "bash",
                str(_INSTALL),
                "local",
                "operators",
                "--k3s",
                "--bundle-dir",
                str(bundles),
                "--files-dir",
                str(out),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert (out / "keycloak-operator" / "kubernetes.yml").read_text() == (
            "kind: Deployment\n"
        )
        assert f"export OPERATOR_FILES_DIR={out}" in r.stdout


class TestTheDevInfraBundle:
    """The dev-infra stage carries the operand images the local data and auth
    services run (fangorn-data's and fangorn-auth's CRs). Its rows come from
    operator-images.manifest, and install.sh reads each image's source, tag and
    ECR repo back from the bundle's manifest.json — no second hand-kept map."""

    @staticmethod
    def _dev_infra_images() -> list[str]:
        match = re.search(r"^DEV_INFRA_IMAGES=\(([^)]*)\)$", _BUNDLE.read_text(), re.M)
        assert match, "bundle.sh no longer declares DEV_INFRA_IMAGES"
        return match.group(1).split()

    def test_every_image_is_a_manifest_row(self):
        assert set(self._dev_infra_images()) <= _image_names()

    def test_it_covers_the_local_data_and_auth_operands(self):
        expected = {
            image
            for chart, images in _FIRST_PARTY_CHART_IMAGES.items()
            if chart.startswith(("fangorn-data ", "auth "))
            for image in images
        }
        assert expected == set(self._dev_infra_images())

    def test_install_has_no_hardcoded_image_map(self):
        body = _INSTALL.read_text().split("load_dev_infra() {", 1)[1]
        body = body.split("\n}\n", 1)[0]
        assert "docker.io/" not in body and "quay.io/" not in body
        assert ".images[$n].source" in body

    def test_install_pushes_each_image_from_the_bundle_manifest(self, tmp_path):
        staging = tmp_path / "staging"
        (staging / "images").mkdir(parents=True)
        (staging / "images" / "valkey.tar").write_bytes(b"")
        (staging / "manifest.json").write_text(
            json.dumps({
                "stage": "dev-infra",
                "images": {
                    "valkey": {
                        "source": "docker.io/valkey/valkey",
                        "tag": "9.0.6-alpine",
                        "ecr_repo": "valkey/valkey",
                    }
                },
            })
        )
        bundles = tmp_path / "bundles"
        bundles.mkdir()
        with tarfile.open(bundles / "fangorn-dev-infra-1.0.0.tar.gz", "w:gz") as tar:
            tar.add(staging, arcname=".")
        r = subprocess.run(  # nosec B603 B607
            [
                "bash",
                str(_INSTALL),
                "review1",
                "dev-infra",
                "--dry-run",
                "--bundle-dir",
                str(bundles),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(tmp_path),
                "AWS_ACCOUNT": "123456789012",
                "AWS_REGION": "us-west-2",
            },
        )
        assert r.returncode == 0, r.stdout + r.stderr
        dst = (
            "123456789012.dkr.ecr.us-west-2.amazonaws.com/fangorn-review1/valkey/valkey"
        )
        assert (
            f"docker tag docker.io/valkey/valkey:9.0.6-alpine {dst}:9.0.6-alpine"
            in (r.stdout)
        )
        assert f"docker push {dst}:9.0.6-alpine" in r.stdout

    def test_install_refuses_an_image_the_manifest_does_not_describe(self, tmp_path):
        staging = tmp_path / "staging"
        (staging / "images").mkdir(parents=True)
        (staging / "images" / "postgres.tar").write_bytes(b"")
        (staging / "manifest.json").write_text('{"stage": "dev-infra", "images": {}}')
        bundles = tmp_path / "bundles"
        bundles.mkdir()
        with tarfile.open(bundles / "fangorn-dev-infra-1.0.0.tar.gz", "w:gz") as tar:
            tar.add(staging, arcname=".")
        r = subprocess.run(  # nosec B603 B607
            [
                "bash",
                str(_INSTALL),
                "local",
                "dev-infra",
                "--k3s",
                "--dry-run",
                "--bundle-dir",
                str(bundles),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        )
        assert r.returncode != 0
        assert "postgres.tar is not described" in r.stderr

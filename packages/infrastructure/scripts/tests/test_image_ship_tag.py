"""A third-party image Fangorn rebuilds ships under a tag naming its build.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Each docker/third-party/<name>/ rebuild used to ship under its upstream tag
(metrics-server's v0.9.1). Builds are not reproducible, so every pipeline
re-pushed that tag with a new digest: a mutable tag, and one that never changed
image.tag, so install-operators.sh's skip gate never rolled a fixed build out.

image_ship_tag (scripts/_manifest-lib.sh) is `<upstream tag>-fangorn.<hash>`,
the hash over everything the build reads (scripts/rebuild-stamp.sh
third-party/<name>). These hold that it is stable, moves with each build input
and nothing else, and is what install-operators.sh sets for every rebuilt
operator. Each mutation runs on a copy of packages/infrastructure, so the
checkout is never touched.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._install_operators_harness import (
    AWS_ENV,
    SHIP,
    V,
    full_values,
    installs,
    ok,
    set_values,
)

_INFRA = Path(__file__).resolve().parents[2]
_REPO = _INFRA.parents[1]
_RAISE_GO_DEPS = "packages/infrastructure/docker/raise-go-deps.sh"
_SHIP_TAG = re.compile(r"(?P<upstream>.+)-fangorn\.[0-9a-f]{12}")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A repository root holding a copy of what image_ship_tag reads."""
    infra = tmp_path / "packages" / "infrastructure"
    (infra / "scripts").mkdir(parents=True)
    for name in (
        "operator-versions.env",
        "operator-images.manifest",
        "operator-charts.manifest",
    ):
        shutil.copy(_INFRA / name, infra / name)
    for name in ("_manifest-lib.sh", "rebuild-stamp.sh"):
        shutil.copy(_INFRA / "scripts" / name, infra / "scripts" / name)
    shutil.copytree(_INFRA / "docker", infra / "docker")
    return tmp_path


def _ship_tag(root: Path, name: str, **env: str) -> str:
    """image_ship_tag <name> with the tree's versions, overridden by `env`."""
    infra = root / "packages" / "infrastructure"
    overrides = "".join(f"{key}={value}\n" for key, value in env.items())
    script = (
        f'source "{infra}/operator-versions.env"\n{overrides}'
        f'source "{infra}/scripts/_manifest-lib.sh"\n'
        f'image_ship_tag "{name}"\n'
    )
    result = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _append(path: Path, text: str) -> None:
    path.write_text(path.read_text() + text)


class TestTheTag:
    def test_a_rebuilt_image_ships_under_its_upstream_tag_and_a_hash(self):
        match = _SHIP_TAG.fullmatch(_ship_tag(_REPO, "metrics-server"))
        assert match, _ship_tag(_REPO, "metrics-server")
        assert match["upstream"] == V["METRICS_SERVER_IMAGE_VERSION"]

    def test_it_is_the_same_every_time(self):
        assert _ship_tag(_REPO, "metrics-server") == _ship_tag(_REPO, "metrics-server")

    def test_an_image_mirrored_as_published_keeps_its_upstream_tag(self):
        assert _ship_tag(_REPO, "cert-manager-webhook") == V["CERT_MANAGER_VERSION"]
        assert _ship_tag(_REPO, "valkey") == V["VALKEY_VERSION"]

    def test_every_rebuilt_image_has_one(self):
        rebuilt = sorted(
            p.parent.name
            for p in (_INFRA / "docker" / "third-party").glob("*/Dockerfile")
        )
        assert len(rebuilt) == 18
        for name in rebuilt:
            assert _SHIP_TAG.fullmatch(SHIP[name]), (name, SHIP[name])

    def test_the_stamp_needs_no_network_or_clock(self, tree: Path):
        """Build, mirror, bundle and install compute it apart, so a value that
        could differ between them would ship one tag and deploy another."""
        assert _ship_tag(tree, "metrics-server") == _ship_tag(_REPO, "metrics-server")


class TestItMovesWithEachBuildInput:
    def test_the_dockerfile(self, tree: Path):
        before = _ship_tag(tree, "metrics-server")
        _append(
            tree
            / "packages/infrastructure/docker/third-party/metrics-server/Dockerfile",
            "# edited\n",
        )
        assert _ship_tag(tree, "metrics-server") != before

    def test_a_file_the_dockerfile_copies(self, tree: Path):
        """metrics-server COPYs raise-go-deps.sh from the repository."""
        before = _ship_tag(tree, "metrics-server")
        _append(tree / _RAISE_GO_DEPS, "# edited\n")
        assert _ship_tag(tree, "metrics-server") != before

    def test_a_file_on_a_continued_copy_line(self, tree: Path):
        """spark-operator-controller COPYs pruned-jars.txt on a `\\` continuation."""
        pruned = (
            tree / "packages/infrastructure/docker/third-party"
            "/spark-operator-controller/pruned-jars.txt"
        )
        before = _ship_tag(tree, "spark-operator-controller")
        _append(pruned, "edited.jar\n")
        assert _ship_tag(tree, "spark-operator-controller") != before

    def test_not_a_stage_copy(self):
        listed = subprocess.run(  # nosec B603 B607
            [
                "sh",
                str(_INFRA / "scripts" / "rebuild-stamp.sh"),
                "--inputs",
                "third-party/spark-operator-controller",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        assert listed == [
            "packages/infrastructure/docker/third-party/spark-operator-controller/Dockerfile",
            "packages/infrastructure/docker/maven-jars.sh",
            _RAISE_GO_DEPS,
            "packages/infrastructure/docker/spark/prune-jars.py",
            "packages/infrastructure/docker/spark/replace-jars.sh",
            "packages/infrastructure/docker/third-party/spark-operator-controller/pruned-jars.txt",
        ]

    def test_the_upstream_tag(self, tree: Path):
        before = _ship_tag(tree, "metrics-server")
        after = _ship_tag(tree, "metrics-server", METRICS_SERVER_IMAGE_VERSION="v0.9.2")
        assert after.startswith("v0.9.2-fangorn.")
        assert after.removeprefix("v0.9.2") != before.removeprefix("v0.9.1")

    def test_the_patch_epoch_for_an_image_that_takes_it(self, tree: Path):
        """kubectl's Dockerfile declares ARG SECURITY_PATCH_EPOCH."""
        before = _ship_tag(tree, "kubectl")
        assert _ship_tag(tree, "kubectl", SECURITY_PATCH_EPOCH="W1") != before

    def test_not_the_patch_epoch_for_a_dockerfile_without_the_arg(self, tree: Path):
        """The stamp hashes the epoch only for a Dockerfile that takes it."""
        dockerfile = (
            tree
            / "packages/infrastructure/docker/third-party/metrics-server/Dockerfile"
        )
        dockerfile.write_text(
            "".join(
                line
                for line in dockerfile.read_text().splitlines(keepends=True)
                if not line.startswith("ARG SECURITY_PATCH_EPOCH")
            )
        )
        before = _ship_tag(tree, "metrics-server")
        assert _ship_tag(tree, "metrics-server", SECURITY_PATCH_EPOCH="W1") == before

    def test_an_unrelated_file_does_not_move_it(self, tree: Path):
        before = _ship_tag(tree, "metrics-server")
        _append(tree / "packages/infrastructure/docker/maven-jars.sh", "# edited\n")
        assert _ship_tag(tree, "metrics-server") == before


class TestTheCommittedEpoch:
    def test_it_is_a_patch_week(self):
        assert re.fullmatch(r"W\d+", V["SECURITY_PATCH_EPOCH"])

    def test_every_rebuilt_image_takes_it(self):
        """The epoch is the one refresh knob: without the ARG, a bump would leave
        an image, and the floating base tag it was first built from, frozen."""
        missing = []
        for dockerfile in sorted((_INFRA / "docker/third-party").glob("*/Dockerfile")):
            final_stage = dockerfile.read_text().rpartition("\nFROM ${BASE_IMAGE}")[2]
            if not re.search(r"^ARG SECURITY_PATCH_EPOCH\b", final_stage, re.MULTILINE):
                missing.append(dockerfile.parent.name)
        assert missing == []

    def test_every_build_passes_it(self):
        """A date-derived epoch here would change the build without the tag."""
        lib = (_INFRA / "scripts" / "_manifest-lib.sh").read_text()
        assert '--build-arg "SECURITY_PATCH_EPOCH=${SECURITY_PATCH_EPOCH:?' in lib


class TestInstallOperatorsSetsTheShipTags:
    """Every rebuilt operator's tag is its ship tag, so a new build rolls it."""

    @pytest.fixture
    def releases(self, tmp_path: Path) -> dict[str, dict[str, str]]:
        calls = ok(tmp_path, *full_values(tmp_path), env=AWS_ENV)
        return {name: set_values(args) for name, args in installs(calls).items()}

    def test_each_rebuilt_operator(self, releases: dict[str, dict[str, str]]):
        expected = {
            ("envoy-gateway", "global.images.envoyGateway.image"): (
                f"/envoyproxy/gateway:{SHIP['envoy-gateway']}"
            ),
            ("cert-manager", "image.tag"): SHIP["cert-manager-controller"],
            ("metrics-server", "image.tag"): SHIP["metrics-server"],
            ("external-dns", "image.tag"): SHIP["external-dns"],
            ("kserve", "kserve.storage.tag"): SHIP["kserve-storage-initializer"],
            ("kserve", "kserve.controller.tag"): SHIP["kserve-controller"],
            ("kserve", "kserve.controller.rbacProxyImage"): (
                f"/brancz/kube-rbac-proxy:{SHIP['kube-rbac-proxy']}"
            ),
            ("kserve-runtime-configs", "kserve.servingruntime.sklearnserver.tag"): (
                SHIP["kserve-sklearnserver"]
            ),
            ("flink-kubernetes-operator", "image.tag"): SHIP["flink-operator"],
            ("spark-operator", "image.tag"): SHIP["spark-operator-controller"],
        }
        for (release, key), value in expected.items():
            assert release in releases, release
            assert releases[release][key].endswith(value), (release, key)
            assert _SHIP_TAG.search(releases[release][key]), (release, key)

    def test_cert_managers_other_images_stay_upstream(
        self, releases: dict[str, dict[str, str]]
    ):
        """Only the controller is rebuilt; the chart tags the rest."""
        cm = releases["cert-manager"]
        for part in ("webhook", "cainjector", "startupapicheck"):
            assert f"{part}.image.tag" not in cm

    def test_no_pod_annotation_or_pull_policy_works_around_the_tag(
        self, releases: dict[str, dict[str, str]]
    ):
        ms = releases["metrics-server"]
        assert "image.pullPolicy" not in ms
        assert not [key for key in ms if key.startswith("podAnnotations")]

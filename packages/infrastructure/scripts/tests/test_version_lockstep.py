"""Guards on versions declared in more than one place.

A version declared in more than one place must move in lockstep: a copy that
falls behind, or an untracked tag such as `latest`, drifts without any error.
These assertions are static, so they run in unit CI.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._duckdb_extensions import EXTENSIONS

REPO_ROOT = Path(__file__).resolve().parents[4]
DOCKER_DIR = REPO_ROOT / "packages/infrastructure/docker"
FETCH_SCRIPT = REPO_ROOT / "packages/infrastructure/scripts/fetch-build-inputs.sh"
EXTENSIONS_MODULE = REPO_ROOT / "src/heartwood/fangorn/heartwood/duckdb/extensions.py"
ROOT_PYPROJECT = REPO_ROOT / "pyproject.toml"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
OPERATOR_VERSIONS = REPO_ROOT / "packages/infrastructure/operator-versions.env"
OPERATOR_IMAGES = REPO_ROOT / "packages/infrastructure/operator-images.manifest"

_UV_IMAGE = re.compile(r"(?:ghcr\.io/astral-sh/uv|\$\{UV_IMAGE\}):(\S+)")
_UV_ARG = re.compile(
    r"^# renovate: datasource=pypi depName=uv versioning=pep440\n"
    r"ARG UV_VERSION=(\S+)$",
    re.MULTILINE,
)
_UV_PIN = re.compile(r'"uv==([^"]+)"')
_RUFF_REQUIREMENT = re.compile(r'"ruff\s*(?:[=<>!~;\[]|")')
_RUFF_PIN = re.compile(r'"ruff==(\d+\.\d+\.\d+)"')
_NPM_FROM_PACKAGE_MANAGER = re.compile(
    r"npm install -g \"\$\(node -p 'require\(\"[^\"]+/package\.json\"\)\.packageManager'\)\""
)
_NPM_BY_VERSION = re.compile(r"npm install -g \"?npm@")
_EXACT_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_DUCKDB_PIN = re.compile(r'"duckdb==([^"]+)"')
_POOL_EXTENSIONS = re.compile(r"^DEFAULT_EXTENSIONS = \[([^\]]*)\]$", re.MULTILINE)


def _dockerfiles() -> list[Path]:
    return sorted(p for p in DOCKER_DIR.rglob("Dockerfile*") if p.is_file())


def _compile(patterns: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(pattern.strip("/")) for pattern in patterns]


class TestUvImagePins:
    """Every image takes uv from one PyPI-annotated `UV_VERSION` ARG.

    The ghcr image tags carry no release timestamps, so under
    `minimumReleaseAgeBehaviour: timestamp-optional` the dockerfile manager
    bumped them at once while the PyPI pin waited out `minimumReleaseAge` —
    every uv-toolchain MR shipped an image ahead of the pin. Annotating the ARG
    as `pypi:uv` gives both declarations one release timeline.
    """

    @pytest.mark.parametrize(
        "dockerfile",
        [p for p in _dockerfiles() if _UV_IMAGE.search(p.read_text())],
        ids=lambda p: str(p.relative_to(DOCKER_DIR)),
    )
    def test_uv_image_tag_comes_from_the_pypi_annotated_arg(self, dockerfile: Path):
        text = dockerfile.read_text()
        assert set(_UV_IMAGE.findall(text)) == {"${UV_VERSION}"}, (
            f"{dockerfile.name} pulls the uv image by a literal tag, which the "
            "dockerfile manager would bump on the image's own timeline"
        )
        versions = _UV_ARG.findall(text)
        assert len(versions) == 1, (
            f"{dockerfile.name} must declare `ARG UV_VERSION` once, directly under "
            "`# renovate: datasource=pypi depName=uv versioning=pep440`"
        )
        assert _EXACT_VERSION.match(versions[0]), versions[0]

    def test_images_and_dev_dependency_run_the_same_uv(self):
        tags = {
            str(p.relative_to(DOCKER_DIR)): version
            for p in _dockerfiles()
            for version in _UV_ARG.findall(p.read_text())
        }
        assert len(tags) == 5, tags
        pin = _UV_PIN.search(ROOT_PYPROJECT.read_text())
        assert pin, "root pyproject.toml must pin uv exactly (uv==X.Y.Z)"
        tags["pyproject.toml"] = pin.group(1)
        assert len(set(tags.values())) == 1, tags


_NODE_IMAGE = "public.ecr.aws/docker/library/node"
_NODE_IMAGE_TAG = re.compile(
    r"^FROM\s+public\.ecr\.aws/docker/library/node:(\d+)-", re.M
)
_ARG_DEFAULT = re.compile(r"^ARG (\w+)=(\S+)$", re.M)


def _expand_arg_defaults(text: str) -> str:
    """Substitute each ``${NAME}`` with its ``ARG NAME=default``, as Renovate's
    dockerfile manager does, so a mirror-overridable image is still read."""
    for name, default in _ARG_DEFAULT.findall(text):
        text = text.replace(f"${{{name}}}", default)
    return text


_NODE_ARG = re.compile(
    r"^# renovate: datasource=node-version depName=node\n"
    r"ARG NODE_VERSION=(\d+)\.\d+\.\d+$",
    re.MULTILINE,
)


class TestNodePins:
    """The UI images ship the Node major the dev/CI image tests on.

    Two package identities declare one toolchain: the `node` image tag in the
    UI Dockerfiles (dockerfile manager) and `NODE_VERSION` in the dev image
    (node-version datasource). Lint and jest run in the dev image, so a split
    ships a runtime nothing tested. The dev image also runs the Renovate CLI,
    whose `engines.node` bounds how far both may move.
    """

    _UI_DOCKERFILES = (
        DOCKER_DIR / "ui/Dockerfile",
        DOCKER_DIR / "ui/Dockerfile.base",
    )

    @pytest.mark.parametrize("dockerfile", _UI_DOCKERFILES, ids=lambda p: p.name)
    def test_ui_image_runs_the_dev_image_node_major(self, dockerfile: Path):
        dev = _NODE_ARG.search((DOCKER_DIR / "dev/Dockerfile").read_text())
        assert dev, "dev/Dockerfile has no annotated NODE_VERSION"
        tags = _NODE_IMAGE_TAG.findall(_expand_arg_defaults(dockerfile.read_text()))
        assert tags, f"{dockerfile.name} has no {_NODE_IMAGE} stage"
        assert set(tags) == {dev.group(1)}, (dockerfile.name, tags, dev.group(1))


class TestNpmFromPackageManager:
    """Images install the npm named by the root package.json's packageManager."""

    @pytest.mark.parametrize("dockerfile", ["dev/Dockerfile", "ui/Dockerfile"])
    def test_image_installs_the_package_manager_npm(self, dockerfile: str):
        assert _NPM_FROM_PACKAGE_MANAGER.search((DOCKER_DIR / dockerfile).read_text())

    def test_no_image_installs_npm_by_its_own_version(self):
        named = [
            str(p.relative_to(DOCKER_DIR))
            for p in _dockerfiles()
            if _NPM_BY_VERSION.search(p.read_text())
        ]
        assert not named, f"install packageManager's npm instead: {named}"


class TestDuckdbPins:
    def test_images_get_extensions_for_the_python_duckdb(self, tmp_path: Path):
        pins = {
            str(p.relative_to(REPO_ROOT)): version
            for p in sorted((REPO_ROOT / "src").glob("*/pyproject.toml"))
            for version in _DUCKDB_PIN.findall(p.read_text())
        }
        assert pins, "no duckdb== pins found under src/"
        assert len(set(pins.values())) == 1, f"duckdb pins disagree: {pins}"
        planned = subprocess.run(
            [
                *("sh", str(FETCH_SCRIPT), "--platform", "linux/amd64"),
                *("--out", str(tmp_path), "--dry-run"),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        fetched = set(re.findall(r"/v([^/]+)/linux_amd64/", planned))
        assert fetched == set(pins.values()), (
            f"fetch-build-inputs.sh fetches {fetched}, python pins {pins}"
        )

    def test_fetch_script_covers_every_extension_the_pool_loads(self):
        baked = set(EXTENSIONS)
        pool_list = _POOL_EXTENSIONS.search(EXTENSIONS_MODULE.read_text())
        assert pool_list, (
            "DEFAULT_EXTENSIONS not found in fangorn.heartwood.duckdb.extensions"
        )
        loaded = set(re.findall(r'"([^"]+)"', pool_list.group(1)))
        assert baked == loaded, (
            f"fetch-build-inputs.sh fetches {baked}, pool loads {loaded}"
        )


_SPARK_DOCKERFILE = DOCKER_DIR / "spark/Dockerfile"
_SPARK_PYPROJECT = REPO_ROOT / "packages/services/spark-iceberg/pyproject.toml"
_SPARK_ARG = re.compile(r"^ARG SPARK_VERSION=(\S+)$", re.M)
_PYSPARK_PIN = re.compile(r'"pyspark==([^"]+)"')


class TestSparkPins:
    def test_pyspark_matches_the_spark_image(self):
        image = _SPARK_ARG.findall(_SPARK_DOCKERFILE.read_text())
        python = _PYSPARK_PIN.findall(_SPARK_PYPROJECT.read_text())
        assert len(image) == 1, f"expected one SPARK_VERSION ARG, found {image}"
        assert len(python) == 1, f"expected one pyspark== pin, found {python}"
        assert python == image, (
            f"pyspark=={python[0]} runs on the apache/spark:{image[0]} JVM; "
            "the flink-spark-stack group must move both"
        )


class TestRuffPins:
    """ruff has exactly one pin: the root dev group, locked in uv.lock.

    The pre-commit ruff hooks used to come from the ruff-pre-commit mirror,
    a second pin Renovate resolved from a different datasource (github-tags)
    with a different release timestamp. Grouping both in one MR never forced
    them to the same version, so ruff-toolchain MRs routinely shipped half a
    bump and needed a hand fix-up. The hooks now run the uv-locked ruff, so
    there is nothing left to skew.
    """

    @staticmethod
    def _repos() -> list[dict]:
        return yaml.safe_load(PRE_COMMIT_CONFIG.read_text())["repos"]

    def test_no_pre_commit_repo_ships_its_own_ruff(self):
        remote = [
            repo["repo"]
            for repo in self._repos()
            if repo["repo"] != "local"
            and (
                "ruff" in repo["repo"]
                or any("ruff" in hook["id"] for hook in repo["hooks"])
            )
        ]
        assert not remote, (
            f"{remote} pins a second ruff beside the root dev group; run the "
            "uv-locked ruff from a `repo: local` hook instead"
        )

    @pytest.mark.parametrize(
        ("hook_id", "subcommand"), [("ruff", "check"), ("ruff-format", "format")]
    )
    def test_ruff_hook_runs_the_locked_ruff(self, hook_id: str, subcommand: str):
        hooks = [
            hook
            for repo in self._repos()
            if repo["repo"] == "local"
            for hook in repo["hooks"]
            if hook["id"] == hook_id
        ]
        assert len(hooks) == 1, f"expected one local `{hook_id}` hook, got {hooks}"
        hook = hooks[0]
        assert hook["language"] == "system", hook
        assert hook["entry"].startswith(f"uv run --no-sync ruff {subcommand} "), hook

    def test_ruff_is_pinned_exactly_once_in_the_root_dev_group(self):
        listed = subprocess.run(
            ["git", "ls-files", "pyproject.toml", "*/pyproject.toml"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        declarations = {
            relative: count
            for relative in listed.stdout.split()
            if (
                count := len(
                    _RUFF_REQUIREMENT.findall((REPO_ROOT / relative).read_text())
                )
            )
        }
        assert declarations == {"pyproject.toml": 1}, (
            f"ruff must be declared once, in the root dev group: {declarations}"
        )
        assert _RUFF_PIN.search(ROOT_PYPROJECT.read_text()), (
            "root pyproject.toml must pin ruff exactly (ruff==X.Y.Z)"
        )


class TestKeycloakPins:
    """The Keycloak Operator supports exactly one Keycloak release: its own.

    helm/auth's Keycloak CR runs quay.io/keycloak/keycloak:KEYCLOAK_VERSION under
    the operator keycloak-operator.sh installs at KEYCLOAK_OPERATOR_VERSION. An
    operator newer or older than the server it reconciles is unsupported, so the
    two pins must be equal and Renovate must move them in one MR.
    """

    @staticmethod
    def _pin(name: str) -> tuple[str, str]:
        """(value, the `# renovate:` comment directly above it)."""
        match = re.search(
            rf"^(# renovate: [^\n]+)\n{name}=(\S+)$",
            OPERATOR_VERSIONS.read_text(),
            re.MULTILINE,
        )
        assert match, f"{name} is not pinned under a `# renovate:` comment"
        return match.group(2), match.group(1)

    def test_operator_and_server_versions_are_equal(self):
        operator, _ = self._pin("KEYCLOAK_OPERATOR_VERSION")
        server, _ = self._pin("KEYCLOAK_VERSION")
        assert operator == server, (
            f"KEYCLOAK_OPERATOR_VERSION={operator} but KEYCLOAK_VERSION={server}: "
            "the operator only supports the Keycloak release it was built with"
        )

    def test_the_operator_pin_is_a_literal(self):
        """`${KEYCLOAK_VERSION}` would hide it from Renovate's regex manager."""
        operator, _ = self._pin("KEYCLOAK_OPERATOR_VERSION")
        assert _EXACT_VERSION.match(operator), operator

    def test_the_operator_tracks_its_quay_image(self):
        """The quay.io operator image, not the manifest repo's GitHub tags.

        Renovate has no GitHub token, so a github-tags lookup fails. The image
        tag is the manifest tag: keycloak-k8s-resources' kubernetes.yml at tag
        X runs quay.io/keycloak/keycloak-operator:X.
        """
        _, comment = self._pin("KEYCLOAK_OPERATOR_VERSION")
        assert comment == (
            "# renovate: datasource=docker depName=keycloak/keycloak-operator "
            "registryUrl=https://quay.io"
        )

    def test_the_tracked_image_is_the_mirrored_operator_image(self):
        """Renovate watches the image operator-images.manifest mirrors."""
        _, comment = self._pin("KEYCLOAK_OPERATOR_VERSION")
        fields = dict(f.split("=", 1) for f in comment.split()[2:])
        tracked = (
            f"{fields['registryUrl'].removeprefix('https://')}/{fields['depName']}"
        )
        rows = [
            line.split("|")
            for line in OPERATOR_IMAGES.read_text().splitlines()
            if line and not line.startswith("#")
        ]
        mirrored = {row[1] for row in rows if row[2] == "${KEYCLOAK_OPERATOR_VERSION}"}
        assert mirrored == {tracked}, (tracked, mirrored)


class TestGrafanaOperatorPins:
    """The Grafana Operator chart runs its own appVersion image, `v<chart>`.

    install-operators.sh installs the chart at GRAFANA_OPERATOR_VERSION and sets
    its image tag to GRAFANA_OPERATOR_IMAGE_VERSION (the tag the ECR mirror
    carries). A chart bump without the image would run an operator its CRDs were
    not built for, so the two must agree and Renovate must move them together.
    """

    _NAMES = ("GRAFANA_OPERATOR_VERSION", "GRAFANA_OPERATOR_IMAGE_VERSION")

    @staticmethod
    def _pin(name: str) -> tuple[str, str]:
        """(value, the `# renovate:` comment directly above it)."""
        match = re.search(
            rf"^(# renovate: [^\n]+)\n{name}=(\S+)$",
            OPERATOR_VERSIONS.read_text(),
            re.MULTILINE,
        )
        assert match, f"{name} is not pinned under a `# renovate:` comment"
        return match.group(2), match.group(1)

    def test_the_image_is_v_and_the_chart_version(self):
        chart, _ = self._pin("GRAFANA_OPERATOR_VERSION")
        image, _ = self._pin("GRAFANA_OPERATOR_IMAGE_VERSION")
        assert _EXACT_VERSION.match(chart), chart
        assert image == f"v{chart}", (
            f"GRAFANA_OPERATOR_IMAGE_VERSION={image} but "
            f"GRAFANA_OPERATOR_VERSION={chart}: the chart runs image v<chart>"
        )


OPERATOR_CHARTS = REPO_ROOT / "packages/infrastructure/operator-charts.manifest"
_SIMPLE_VAR = re.compile(r"^\$\{([A-Z0-9_]+)\}$")


def _annotation(name: str) -> dict[str, str] | None:
    """The `# renovate:` fields directly above NAME= in operator-versions.env."""
    match = re.search(
        rf"^# renovate: ([^\n]+)\n{name}=\S+$",
        OPERATOR_VERSIONS.read_text(),
        re.MULTILINE,
    )
    if not match:
        return None
    return dict(field.split("=", 1) for field in match.group(1).split())


def _chart_rows() -> dict[str, list[str]]:
    return {
        row[0]: row
        for row in (
            line.split("|")
            for line in OPERATOR_CHARTS.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        )
    }


def _renovate_tracked_chart_pins() -> dict[str, list[str]]:
    """Annotated pins that version a registry-pulled chart row, with those rows.

    A pin can version more than one row (KSERVE_VERSION versions both kserve
    charts); its annotation tracks one of them.
    """
    pins: dict[str, list[str]] = {}
    for name, (_, kind, _, version) in _chart_rows().items():
        var = _SIMPLE_VAR.match(version)
        if kind in {"oci", "https"} and var and _annotation(var.group(1)):
            pins.setdefault(var.group(1), []).append(name)
    return dict(sorted(pins.items()))


def _expected_annotation(chart: str) -> dict[str, str]:
    """The annotation that makes Renovate read CHART where the manifest pulls it."""
    _, kind, source, _ = _chart_rows()[chart]
    if kind == "oci":
        host, _, path = source.removeprefix("oci://").partition("/")
        return {
            "datasource": "docker",
            "depName": path,
            "registryUrl": f"https://{host}",
        }
    return {"datasource": "helm", "depName": chart, "registryUrl": source}


def _ungroup_majors_index(rules: list[dict]) -> int:
    return next(
        i
        for i, rule in enumerate(rules)
        if rule.get("matchUpdateTypes") == ["major"]
        and rule.get("groupName", "x") is None
    )


class TestOperatorChartAnnotations:
    """Renovate reads each operator chart from the source the install pulls.

    A chart published both as an OCI artifact and in an https index releases to
    each on its own pipeline; the cloudnative-pg index still lists 0.13–0.20,
    which ghcr never carried. Renovate tracking one source while
    install-operators.sh and mirror-charts.sh pull the other can propose a
    version the install cannot fetch.
    """

    def test_tracked_charts_are_found(self):
        assert {
            "CNPG_VERSION",
            "OTEL_OPERATOR_VERSION",
            "FLUENT_OPERATOR_VERSION",
            "GRAFANA_OPERATOR_VERSION",
        } <= set(_renovate_tracked_chart_pins())

    @pytest.mark.parametrize("var", sorted(_renovate_tracked_chart_pins()))
    def test_the_annotation_names_the_manifest_source(self, var: str):
        fields = _annotation(var)
        expected = [
            _expected_annotation(chart) for chart in _renovate_tracked_chart_pins()[var]
        ]
        assert any({k: fields.get(k) for k in e} == e for e in expected), (
            var,
            fields,
            expected,
        )


class TestOperatorImagesDerivedFromTheirChart:
    """OTel, CNPG and Fluent images come from the chart release, in its MR.

    Why: packages/infrastructure/AGENTS.md, "Chart-derived operator images".
    Renovate tracks only the chart; sync-derived-versions.py writes the image in
    whichever MR carries the chart, so the chart needs no group of its own. Its
    minor and patch bumps ride infrastructure-dependencies with the other
    ungrouped infrastructure pins, and the ungroup-majors rule gives a major its
    own MR.
    """

    _CHARTS = (
        "CNPG_VERSION",
        "OTEL_OPERATOR_VERSION",
        "FLUENT_OPERATOR_VERSION",
    )

    @pytest.mark.parametrize(
        "var",
        [
            "CNPG_OPERATOR_IMAGE_VERSION",
            "OTEL_OPERATOR_IMAGE_VERSION",
            "FLUENT_OPERATOR_IMAGE_VERSION",
            "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION",
        ],
    )
    def test_each_derived_image_is_mirrored(self, var: str):
        rows = [
            line.split("|")
            for line in OPERATOR_IMAGES.read_text().splitlines()
            if line and not line.startswith("#")
        ]
        assert [row for row in rows if row[2] == f"${{{var}}}"], (
            f"operator-images.manifest mirrors nothing at ${{{var}}}"
        )


class TestCnpgOperandPin:
    """The Postgres operand patches on its own, inside PG major 17.

    It is not the operator's: one CNPG release runs a range of Postgres majors,
    so tying it to the chart would hold every operator bump to an operand
    bump. Its tag (`17.11-minimal-trixie`) is not semver — under the default
    versioning Renovate drops it as `invalid-value` and never bumps it — so it
    needs docker versioning, which keeps the `-minimal-trixie` flavour too.
    """

    def test_the_operand_uses_docker_versioning(self):
        fields = _annotation("CNPG_POSTGRES_IMAGE_VERSION")
        assert fields == {
            "datasource": "docker",
            "depName": "cloudnative-pg/postgresql",
            "registryUrl": "https://ghcr.io",
            "versioning": "docker",
        }

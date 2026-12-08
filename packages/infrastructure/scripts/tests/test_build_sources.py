"""The python and ui images build from whichever package sources the operator names.

docs/deployment/build-from-source.md promises that one file,
build-sources.local.env, moves every network source of those images, and that a
build downloads nothing else. A setting that never reaches its Dockerfile stage,
or a new download inside a Dockerfile, would quietly break that on a machine with
no internet access, where nobody can debug it.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess  # nosec B404
import tarfile
import tomllib
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._duckdb_extensions import EXTENSIONS

REPO_ROOT = Path(__file__).resolve().parents[4]
DOCKER_DIR = REPO_ROOT / "packages/infrastructure/docker"
ARGS_SCRIPT = REPO_ROOT / "packages/infrastructure/scripts/build-sources-args.sh"
SOURCES_SCRIPT = DOCKER_DIR / "build-sources.sh"
GUIDE = REPO_ROOT / "docs/deployment/build-from-source.md"
CI_SOURCES = DOCKER_DIR / "build-sources.ci.env"
# The settings build-sources.sh acts on, which CI must exercise. PIP_TRUSTED_HOST
# is left out on purpose: CI never skips TLS verification.
CI_EXERCISED = {"APT_MIRROR", "APK_MIRROR", "PIP_INDEX_URL", "NPM_REGISTRY"}

DOCKERFILES = {
    "python": ["python/Dockerfile.base", "python/Dockerfile"],
    "ui": ["ui/Dockerfile.base", "ui/Dockerfile"],
}
ALL_DOCKERFILES = sorted(df for dfs in DOCKERFILES.values() for df in dfs)
# The mirror settings each stage that runs build-sources.sh must declare, or
# the setting never reaches the script there.
STAGE_SETTINGS = {
    "python/Dockerfile.base": {"APT_MIRROR", "PIP_INDEX_URL", "PIP_TRUSTED_HOST"},
    "python/Dockerfile": {"APT_MIRROR"},
    "ui/Dockerfile.base": {"APK_MIRROR", "NPM_REGISTRY"},
    "ui/Dockerfile": {"APK_MIRROR", "NPM_REGISTRY"},
}

_KEYS = re.compile(r'^KEYS="([^"]+)"$', re.MULTILINE)
_DOWNLOAD = re.compile(r"\b(curl|wget)\s+(-|\S*://)")
_FROM = re.compile(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)
_DEBIAN_SOURCES = """Types: deb
URIs: http://deb.debian.org/debian
Suites: trixie trixie-updates

Types: deb
URIs: http://deb.debian.org/debian-security
Suites: trixie-security
"""
_APK_REPOSITORIES = """https://dl-cdn.alpinelinux.org/alpine/v3.24/main
https://dl-cdn.alpinelinux.org/alpine/v3.24/community
"""
_GUIDE_ROW = re.compile(r"^\| `([A-Z_]+)` \| (.+?) \| (\w+) \|$", re.MULTILINE)


def _known_settings() -> set[str]:
    match = _KEYS.search(ARGS_SCRIPT.read_text())
    assert match, "KEYS not found in build-sources-args.sh"
    return set(match.group(1).split())


def _guide_rows() -> dict[str, tuple[str, str]]:
    return {
        key: (source.strip("`"), image)
        for key, source, image in _GUIDE_ROW.findall(GUIDE.read_text())
    }


def _instructions(dockerfile: str) -> list[str]:
    """Dockerfile instructions with continuation lines joined."""
    text = (DOCKER_DIR / dockerfile).read_text().replace("\\\n", " ")
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _stages(dockerfile: str) -> list[list[str]]:
    stages: list[list[str]] = []
    for line in _instructions(dockerfile):
        if line.startswith("FROM "):
            stages.append([])
        if stages:
            stages[-1].append(line)
    return stages


def _arg_defaults(dockerfile: str) -> dict[str, str]:
    return dict(
        re.findall(
            r"^ARG ([A-Z_]+)=?(\S*)$",
            "\n".join(_instructions(dockerfile)),
            re.MULTILINE,
        )
    )


def _scratch_image(root: Path) -> Path:
    """The files build-sources.sh edits, as a Debian and an Alpine base ship them."""
    (root / "etc/apt/sources.list.d").mkdir(parents=True)
    (root / "etc/apt/sources.list.d/debian.sources").write_text(_DEBIAN_SOURCES)
    (root / "etc/apk").mkdir()
    (root / "etc/apk/repositories").write_text(_APK_REPOSITORIES)
    (root / "etc/ssl/certs").mkdir(parents=True)
    (root / "etc/ssl/certs/ca-certificates.crt").write_text("PUBLIC ROOTS\n")
    (root / "usr/local/share").mkdir(parents=True)
    return root


def _run_sources(root: Path, path: str | None = None, **settings: str) -> None:
    env = {**os.environ, "BUILD_SOURCES_ROOT": str(root), **settings}
    if path:
        env["PATH"] = f"{path}:{env['PATH']}"
    subprocess.run(  # nosec B603 B607
        ["sh", str(SOURCES_SCRIPT)], check=True, capture_output=True, env=env
    )


def _run_args(tmp_path: Path, content: str) -> subprocess.CompletedProcess:
    sources = tmp_path / "build-sources.local.env"
    sources.write_text(content)
    return subprocess.run(  # nosec B603 B607
        ["sh", str(ARGS_SCRIPT)],
        capture_output=True,
        text=True,
        env={**os.environ, "BUILD_SOURCES": str(sources)},
    )


@pytest.fixture(scope="module")
def bundle_checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """packages/infrastructure as committed, the scripts as they are now, and
    build inputs already present, so bundle.sh images downloads nothing."""
    root = tmp_path_factory.mktemp("bundle") / "repo"
    root.mkdir()
    archive = subprocess.run(  # nosec B603 B607
        [
            "git",
            "-C",
            str(REPO_ROOT),
            "archive",
            "HEAD",
            "packages/infrastructure/docker",
            "packages/infrastructure/first-party-images.env",
            "packages/infrastructure/operator-versions.env",
            "packages/infrastructure/operator-images.manifest",
            "packages/infrastructure/operator-charts.manifest",
            "packages/infrastructure/operator-files.manifest",
            "packages/infrastructure/config",
            "packages/infrastructure/helm/fangorn/values.yaml",
            "src/heartwood/pyproject.toml",
            "uv.lock",
            "package.json",
            "package-lock.json",
        ],
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(root, filter="data")
    scripts = "packages/infrastructure/scripts"
    shutil.copytree(
        REPO_ROOT / scripts,
        root / scripts,
        ignore=shutil.ignore_patterns("__pycache__", "tests"),
    )
    pyproject = (root / "src/heartwood/pyproject.toml").read_text()
    version = pyproject.split('"duckdb==', 1)[1].split('"', 1)[0]
    inputs = (
        root
        / "packages/infrastructure/docker/build-inputs/linux_amd64"
        / f"duckdb-extensions/v{version}/linux_amd64"
    )
    inputs.mkdir(parents=True)
    for ext in EXTENSIONS:
        (inputs / f"{ext}.duckdb_extension").write_bytes(b"stub")
    return root


class TestSettings:
    def test_the_guide_documents_exactly_the_known_settings(self):
        assert set(_guide_rows()) == _known_settings()

    @pytest.mark.parametrize("key", sorted(_known_settings()))
    def test_every_setting_is_an_arg_of_the_images_the_guide_names(self, key: str):
        image = _guide_rows()[key][1]
        declaring = [df for df in DOCKERFILES[image] if key in _arg_defaults(df)]
        assert declaring, (
            f"{key} is documented for {image} but no {image} Dockerfile declares it"
        )

    @pytest.mark.parametrize(
        "key", sorted(k for k in _known_settings() if k.endswith("_IMAGE"))
    )
    def test_image_settings_default_to_the_documented_public_source(self, key: str):
        source, image = _guide_rows()[key]
        defaults = {_arg_defaults(df).get(key) for df in DOCKERFILES[image]} - {None}
        assert defaults == {source}, (
            f"{key} defaults to {defaults}, guide says {source}"
        )

    @pytest.mark.parametrize("key", ["APT_MIRROR", "APK_MIRROR"])
    def test_os_mirrors_replace_the_documented_host(self, key: str):
        source, _ = _guide_rows()[key]
        assert source in SOURCES_SCRIPT.read_text()

    @pytest.mark.parametrize("dockerfile", sorted(STAGE_SETTINGS))
    def test_stages_running_build_sources_declare_their_mirrors(self, dockerfile: str):
        stages = [
            s for s in _stages(dockerfile) if "RUN build-sources.sh" in " ".join(s)
        ]
        assert stages, f"{dockerfile} never runs build-sources.sh"
        for stage in stages:
            declared = {
                line.split()[1].split("=")[0]
                for line in stage
                if line.startswith("ARG ")
            }
            missing = STAGE_SETTINGS[dockerfile] - declared
            assert not missing, (
                f"{stage[0]!r} in {dockerfile} does not declare {missing}"
            )


class TestDockerfilesDownloadNothing:
    @pytest.mark.parametrize("dockerfile", ALL_DOCKERFILES)
    def test_no_run_step_downloads_outside_a_package_manager(self, dockerfile: str):
        downloads = [
            line
            for line in _instructions(dockerfile)
            if line.startswith("RUN ") and _DOWNLOAD.search(line)
        ]
        assert not downloads, (
            f"{dockerfile} downloads during the build; fetch it in "
            f"scripts/fetch-build-inputs.sh instead: {downloads}"
        )

    @pytest.mark.parametrize("dockerfile", ALL_DOCKERFILES)
    def test_every_base_image_is_a_setting_or_an_earlier_stage(self, dockerfile: str):
        stages: set[str] = set()
        for line in _instructions(dockerfile):
            match = _FROM.match(line)
            if not match:
                continue
            image, stage = match.groups()
            assert image.startswith("${") or image in stages, (
                f"{dockerfile} pulls {image!r}, which no build source setting can move"
            )
            if stage:
                stages.add(stage)


_SETTING_FROM = re.compile(r"^FROM \$\{([A-Z_]+)\}(\S*)", re.IGNORECASE)


class TestRenovateTracksTheBaseImages:
    """Renovate's dockerfile manager substitutes an ``ARG X=<repo>`` default into
    ``FROM ${X}:<tag>`` and bumps the tag, so every setting-named base image must
    keep that shape, and no raw line may read as a FROM instruction."""

    @pytest.mark.parametrize("dockerfile", ALL_DOCKERFILES)
    def test_each_setting_image_has_a_default_and_a_literal_tag(self, dockerfile: str):
        defaults: dict[str, str] = {}
        for line in _instructions(dockerfile):
            arg = re.match(r"^ARG ([A-Z_]+)=(\S+)$", line)
            if arg:
                defaults[arg.group(1)] = arg.group(2)
            match = _SETTING_FROM.match(line)
            if not match or match.group(1) == "BASE_IMAGE":
                continue
            key, tag = match.groups()
            assert defaults.get(key), (
                f"{dockerfile}: FROM ${{{key}}} has no ARG {key}= default before it"
            )
            tag_arg = re.fullmatch(r":\$\{([A-Z_]+)\}", tag)
            assert re.fullmatch(r":[A-Za-z0-9][\w.-]*", tag) or (
                tag_arg and defaults.get(tag_arg.group(1))
            ), f"{dockerfile}: FROM ${{{key}}} needs a :tag Renovate can read"

    @pytest.mark.parametrize("dockerfile", ALL_DOCKERFILES)
    def test_no_line_reads_as_a_from_instruction(self, dockerfile: str):
        raw = (DOCKER_DIR / dockerfile).read_text().splitlines()
        stray = [
            line
            for i, line in enumerate(raw)
            if re.match(r"\s*from\s", line, re.IGNORECASE)
            and i > 0
            and raw[i - 1].rstrip().endswith("\\")
        ]
        assert not stray, (
            f"{dockerfile}: Renovate reads these continuation lines as FROM: {stray}"
        )


class TestBuildSourcesScript:
    def test_nothing_set_changes_nothing(self, tmp_path: Path):
        root = _scratch_image(tmp_path)
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        _run_sources(root)
        after = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        assert after == before

    def test_os_mirrors_rewrite_the_package_sources(self, tmp_path: Path):
        root = _scratch_image(tmp_path)
        _run_sources(
            root,
            APT_MIRROR="https://apt.mirror.example/",
            APK_MIRROR="https://apk.mirror.example/alpine",
        )
        sources = (root / "etc/apt/sources.list.d/debian.sources").read_text()
        assert "URIs: https://apt.mirror.example/debian\n" in sources
        assert "URIs: https://apt.mirror.example/debian-security\n" in sources
        repositories = (root / "etc/apk/repositories").read_text().split()
        assert repositories == [
            "https://apk.mirror.example/alpine/v3.24/main",
            "https://apk.mirror.example/alpine/v3.24/community",
        ]

    def test_npm_registry_is_npms_global_config(self, tmp_path: Path):
        root = _scratch_image(tmp_path)
        _run_sources(root, NPM_REGISTRY="https://npm.mirror.example/")
        npmrc = (root / "usr/local/etc/npmrc").read_text()
        assert npmrc == "registry=https://npm.mirror.example/\n"

    def test_pip_settings_become_uv_config(self, tmp_path: Path):
        root = _scratch_image(tmp_path)
        _run_sources(
            root,
            PIP_INDEX_URL="https://pypi.mirror.example/simple",
            PIP_TRUSTED_HOST="pypi.mirror.example,10.0.0.5:8443",
        )
        config = tomllib.loads((root / "etc/uv/uv.toml").read_text())
        assert config == {
            "allow-insecure-host": ["pypi.mirror.example", "10.0.0.5:8443"],
            "index": [{"url": "https://pypi.mirror.example/simple", "default": True}],
        }

    @pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
    def test_uv_accepts_the_config_it_writes(self, tmp_path: Path):
        root = _scratch_image(tmp_path)
        (root / "tmp/build-ca").mkdir(parents=True)
        (root / "tmp/build-ca/internal-root.pem").write_text("INTERNAL ROOT\n")
        _run_sources(
            root,
            PIP_INDEX_URL="https://pypi.mirror.example/simple",
            PIP_TRUSTED_HOST="pypi.mirror.example",
        )
        result = subprocess.run(  # nosec B603 B607
            ["uv", "cache", "dir"],
            capture_output=True,
            text=True,
            env={**os.environ, "UV_CONFIG_FILE": str(root / "etc/uv/uv.toml")},
        )
        assert result.returncode == 0, result.stderr
        assert "warning" not in result.stderr, result.stderr

    def test_debian_installs_custom_cas_into_the_system_store(self, tmp_path: Path):
        root = _scratch_image(tmp_path / "root")
        (root / "usr/local/share/ca-certificates").mkdir()
        (root / "tmp/build-ca").mkdir(parents=True)
        (root / "tmp/build-ca/a.pem").write_text("A\n")
        (root / "tmp/build-ca/b.crt").write_text("B\n")
        stubs = tmp_path / "bin"
        stubs.mkdir()
        ran = tmp_path / "update-ca-certificates.ran"
        stub = stubs / "update-ca-certificates"
        stub.write_text(f"#!/bin/sh\ntouch {ran}\n")
        stub.chmod(0o755)
        _run_sources(root, path=str(stubs))
        installed = sorted(
            p.name for p in (root / "usr/local/share/ca-certificates").iterdir()
        )
        assert installed == ["build-a.crt", "build-b.crt"]
        assert ran.exists(), "update-ca-certificates did not run"
        assert not (root / "usr/local/etc/npmrc").exists()
        assert tomllib.loads((root / "etc/uv/uv.toml").read_text()) == {
            "system-certs": True
        }

    def test_alpine_appends_custom_cas_to_the_bundle_for_npm_and_uv(
        self, tmp_path: Path
    ):
        root = _scratch_image(tmp_path)
        (root / "tmp/build-ca").mkdir(parents=True)
        (root / "tmp/build-ca/internal-root.pem").write_text("INTERNAL ROOT\n")
        _run_sources(root)
        bundle = (root / "etc/ssl/certs/ca-certificates.crt").read_text()
        assert bundle == "PUBLIC ROOTS\nINTERNAL ROOT\n"
        assert (root / "usr/local/share/build-ca-bundle.crt").read_text() == bundle
        npmrc = (root / "usr/local/etc/npmrc").read_text()
        assert npmrc == "cafile=/usr/local/share/build-ca-bundle.crt\n"
        assert tomllib.loads((root / "etc/uv/uv.toml").read_text()) == {
            "system-certs": True
        }


class TestBuildSourcesArgs:
    def test_settings_become_build_args_and_blank_ones_are_dropped(
        self, tmp_path: Path
    ):
        result = _run_args(
            tmp_path, "# mirrors\nPYTHON_IMAGE=reg.example/python\nAPT_MIRROR=\n"
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == ["--build-arg=PYTHON_IMAGE=reg.example/python"]

    def test_an_unknown_setting_fails_instead_of_falling_back_to_public(
        self, tmp_path: Path
    ):
        result = _run_args(tmp_path, "PYTHN_IMAGE=reg.example/python\n")
        assert result.returncode != 0
        assert "PYTHN_IMAGE" in result.stderr

    def test_a_line_without_a_value_fails(self, tmp_path: Path):
        result = _run_args(tmp_path, "APT_MIRROR\n")
        assert result.returncode != 0
        assert "not KEY=VALUE" in result.stderr

    def test_quoted_values_lose_their_quotes(self, tmp_path: Path):
        result = _run_args(
            tmp_path, "PIP_INDEX_URL=\"https://p/simple\"\nNPM_REGISTRY='https://n/'\n"
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == [
            "--build-arg=PIP_INDEX_URL=https://p/simple",
            "--build-arg=NPM_REGISTRY=https://n/",
        ]

    def test_no_file_means_public_defaults(self, tmp_path: Path):
        result = subprocess.run(  # nosec B603 B607
            ["sh", str(ARGS_SCRIPT)],
            capture_output=True,
            text=True,
            env={**os.environ, "BUILD_SOURCES": str(tmp_path / "absent.env")},
        )
        assert result.returncode == 0
        assert result.stdout == ""


class TestCiBuildsThroughTheSettings:
    """CI builds the python and ui images through build-sources.ci.env, so a green
    pipeline proves the settings reach every stage and the tools accept them."""

    def _ci_settings(self) -> dict[str, str]:
        return dict(
            line.split("=", 1)
            for line in CI_SOURCES.read_text().splitlines()
            if line and not line.startswith("#")
        )

    def test_ci_exercises_every_mirror_setting_and_trusts_no_host(self):
        assert set(self._ci_settings()) == CI_EXERCISED

    @pytest.mark.parametrize("key", sorted(CI_EXERCISED))
    def test_ci_names_the_public_source(self, key: str):
        public = _guide_rows()[key][0].rstrip("/").replace("http://", "https://")
        assert self._ci_settings()[key].rstrip("/") == public

    def test_the_args_script_accepts_the_ci_file(self):
        result = subprocess.run(  # nosec B603 B607
            ["sh", str(ARGS_SCRIPT)],
            capture_output=True,
            text=True,
            env={**os.environ, "BUILD_SOURCES": str(CI_SOURCES)},
        )
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.split()) == len(CI_EXERCISED)


class TestBundleImagesPassesTheSettings:
    """A recipient builds through `bundle.sh images`, not CI's Kaniko jobs, so
    this proves their build-sources.local.env reaches every docker build."""

    def test_every_base_and_image_build_gets_the_settings(
        self, bundle_checkout: Path, tmp_path: Path
    ):
        sources = tmp_path / "build-sources.local.env"
        sources.write_text(
            "PIP_INDEX_URL=https://pypi.mirror.example/simple\n"
            "NPM_REGISTRY=https://npm.mirror.example/\n"
        )
        stubs = tmp_path / "bin"
        stubs.mkdir()
        log = tmp_path / "docker.log"
        docker = stubs / "docker"
        # The images it saves carry this checkout's rebuild stamp.
        stamp = bundle_checkout / "packages/infrastructure/scripts/rebuild-stamp.sh"
        docker.write_text(
            f'#!/bin/sh\necho "$*" >> {log}\n'
            'case "$*" in *fangorn.rebuild-stamp*fangorn-python:*|'
            f"*fangorn-python:*fangorn.rebuild-stamp*) sh {stamp} python ;;\n"
            f"*fangorn.rebuild-stamp*) sh {stamp} ui ;;\nesac\n"
        )
        docker.chmod(0o755)
        result = subprocess.run(  # nosec B603 B607
            [
                "bash",
                str(bundle_checkout / "packages/infrastructure/scripts/bundle.sh"),
                "images",
                "--prod-only",
                "--output-dir",
                str(tmp_path / "dist"),
            ],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PATH": f"{stubs}:{os.environ['PATH']}",
                "BUILD_SOURCES": str(sources),
                "VERSION_OVERRIDE": "9.9.9",
            },
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        builds = [
            line
            for line in log.read_text().splitlines()
            if line.startswith("buildx build")
        ]
        built = {line.split(" -f ", 1)[1].split()[0] for line in builds}
        for dockerfile in ALL_DOCKERFILES:
            path = bundle_checkout / "packages/infrastructure/docker" / dockerfile
            assert str(path) in built, f"bundle.sh images never built {dockerfile}"
        for line in builds:
            assert (
                "--build-arg=PIP_INDEX_URL=https://pypi.mirror.example/simple" in line
            )
            assert "--build-arg=NPM_REGISTRY=https://npm.mirror.example/" in line


# The scripts that name the python and ui Dockerfiles in their builds. bundle.sh
# builds from first-party-images.env, so TestBundleImagesPassesTheSettings runs it.
BUILD_SCRIPTS = ["Makefile", "packages/infrastructure/scripts/dev-push.sh"]
_SOURCE_ARGS_USE = re.compile(r"\$\$args\b|\$\{SOURCE_ARGS\[@\]")


SOURCES_LIB = REPO_ROOT / "packages/infrastructure/scripts/_build-sources-lib.sh"


class TestEveryBuildScriptPassesTheSettings:
    def test_load_source_args_fills_the_array_from_the_file(self, tmp_path: Path):
        sources = tmp_path / "build-sources.local.env"
        sources.write_text("PIP_INDEX_URL=https://p/simple\nAPT_MIRROR=\n")
        result = subprocess.run(  # nosec B603 B607
            [
                "bash",
                "-c",
                f'set -euo pipefail; source "{SOURCES_LIB}"; load_source_args; '
                'printf "%s\\n" ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"}',
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "BUILD_SOURCES": str(sources)},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.split() == ["--build-arg=PIP_INDEX_URL=https://p/simple"]

    @pytest.mark.parametrize(
        "script",
        [
            "packages/infrastructure/scripts/bundle.sh",
            "packages/infrastructure/scripts/dev-push.sh",
        ],
    )
    def test_the_build_scripts_load_the_settings_from_the_shared_lib(self, script: str):
        text = (REPO_ROOT / script).read_text()
        assert '/_build-sources-lib.sh"' in text, f"{script} does not source the lib"
        assert re.search(r"^\s*load_source_args$", text, re.MULTILINE), (
            f"{script} never calls load_source_args, so SOURCE_ARGS stays empty"
        )

    @pytest.mark.parametrize("script", BUILD_SCRIPTS)
    def test_each_python_and_ui_build_passes_the_settings(self, script: str):
        text = (REPO_ROOT / script).read_text().replace("\\\n", " ")
        builds = [
            line.strip()
            for line in text.splitlines()
            if re.search(r"docker (buildx )?build ", line)
            and any(f"docker/{df}" in line for df in ALL_DOCKERFILES)
        ]
        for dockerfile in ALL_DOCKERFILES:
            assert any(f"docker/{dockerfile} " in b for b in builds), (
                f"{script} has no build of {dockerfile}"
            )
        unpassed = [line for line in builds if not _SOURCE_ARGS_USE.search(line)]
        assert not unpassed, f"{script} builds without the build sources: {unpassed}"

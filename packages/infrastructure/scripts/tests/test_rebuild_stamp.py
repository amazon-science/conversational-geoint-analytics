"""The shipped prod images carry a stamp of what a source-only rebuild can't change.

scripts/rebuild-stamp.sh hashes those inputs; the python and ui prod images
record it in their fangorn.rebuild-stamp label, set by bundle.sh and CI.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_INFRA = _REPO / "packages" / "infrastructure"
_STAMP = _INFRA / "scripts" / "rebuild-stamp.sh"
_IMAGES = ("python", "ui")


def _stamp(*args: str) -> str:
    result = subprocess.run(  # nosec B603 B607
        ["sh", str(_STAMP), *args], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _inputs(image: str) -> list[str]:
    return _stamp("--inputs", image).splitlines()


def _checkout(tmp_path: Path, image: str) -> Path:
    """A copy of the repository holding just the stamp's inputs and a source file."""
    root = tmp_path / "repo"
    for rel in [*_inputs(image), "src/heartwood/fangorn/heartwood/__init__.py"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_REPO / rel, root / rel)
    return root


def _glob(pattern: str) -> re.Pattern:
    """A .dockerignore pattern as Docker matches it: `*` and `?` stay within one
    path segment and `**` spans any number of them."""
    regex = re.escape(pattern).replace(r"\*\*/", "(.*/)?")
    regex = regex.replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
    return re.compile(regex)


def _dockerignored(path: str) -> bool:
    """Whether .dockerignore keeps `path` out of the build context. The last
    pattern that matches the path or one of its parent directories decides."""
    lines = (_REPO / ".dockerignore").read_text().splitlines()
    patterns = [line.strip() for line in lines if line.strip()[:1] not in ("", "#")]
    parts = path.split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    ignored = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        regex = _glob(pattern.removeprefix("!").strip("/"))
        if any(regex.fullmatch(prefix) for prefix in prefixes):
            ignored = not negated
    return ignored


class TestTheStamp:
    @pytest.mark.parametrize("image", _IMAGES)
    def test_is_a_sha256_that_does_not_depend_on_where_the_checkout_is(
        self, image, tmp_path
    ):
        stamp = _stamp(image)
        assert len(stamp) == 64 and int(stamp, 16) >= 0
        assert _stamp(image, str(_checkout(tmp_path, image))) == stamp

    @pytest.mark.parametrize(
        ("image", "rel"),
        [(image, rel) for image in _IMAGES for rel in _inputs(image)],
    )
    def test_changes_with_every_input(self, image, rel, tmp_path):
        root = _checkout(tmp_path, image)
        before = _stamp(image, str(root))
        with (root / rel).open("a") as handle:
            handle.write("\n# changed\n")
        assert _stamp(image, str(root)) != before

    @pytest.mark.parametrize("image", _IMAGES)
    def test_covers_tracked_files_only(self, image):
        for rel in _inputs(image):
            tracked = subprocess.run(  # nosec B603 B607
                ["git", "-C", str(_REPO), "ls-files", "--error-unmatch", rel],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert tracked.returncode == 0, f"{rel} is not a tracked file"

    @pytest.mark.parametrize("image", _IMAGES)
    def test_untracked_files_beside_the_inputs_cannot_change_it(self, image, tmp_path):
        root = _checkout(tmp_path, image)
        before = _stamp(image, str(root))
        docker = root / "packages/infrastructure/docker"
        for rel in ("ca/mirror.pem", f"{image}/notes.txt", "build-sources.local.env"):
            (docker / rel).parent.mkdir(parents=True, exist_ok=True)
            (docker / rel).write_text("site file\n")
        assert _stamp(image, str(root)) == before

    @pytest.mark.parametrize(
        ("image", "rel"),
        [(image, rel) for image in _IMAGES for rel in _inputs(image)],
    )
    def test_every_input_reaches_the_build_context(self, image, rel):
        """The rebuild computes the stamp inside the build, from the context."""
        assert not _dockerignored(rel)

    @pytest.mark.parametrize(
        ("path", "ignored"),
        [
            ("packages/infrastructure/operator-images.manifest", True),
            ("packages/infrastructure/aws/lib/stack.ts", False),
            ("packages/infrastructure/docker/python/Dockerfile", False),
            ("packages/ui/core/src/index.ts", False),
            # A new UI workspace's manifest, which the UI rebuild's check refuses.
            ("packages/ui/maps/package.json", False),
            ("packages/ui/maps/src/index.ts", True),
            ("packages/ui/core/__tests__/a.test.ts", True),
            ("src/xylem/tests/test_x.py", True),
            ("packages/ui/app/node_modules/x/index.js", True),
            ("docs/index.md", True),
            # Finder's files, which would otherwise differ from the shipped tree.
            (
                "packages/roots/geospatial/science/fangorn/roots/geospatial/science/.DS_Store",
                True,
            ),
        ],
    )
    def test_the_dockerignore_reading_matches_known_paths(self, path, ignored):
        assert _dockerignored(path) is ignored

    @pytest.mark.parametrize("image", _IMAGES)
    def test_ignores_a_source_change(self, image, tmp_path):
        root = _checkout(tmp_path, image)
        before = _stamp(image, str(root))
        (root / "src/heartwood/fangorn/heartwood/__init__.py").write_text(
            "changed = 1\n"
        )
        assert _stamp(image, str(root)) == before

    def test_a_missing_input_is_an_error(self, tmp_path):
        root = _checkout(tmp_path, "python")
        (root / "uv.lock").unlink()
        result = subprocess.run(  # nosec B603 B607
            ["sh", str(_STAMP), "python", str(root)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 1
        assert "uv.lock is missing" in result.stderr
        assert result.stdout == ""


class TestTheImagesRecordIt:
    @pytest.mark.parametrize("image", _IMAGES)
    def test_the_prod_stage_labels_the_image_with_it(self, image):
        dockerfile = (_INFRA / "docker" / image / "Dockerfile").read_text()
        prod = dockerfile[dockerfile.index(" AS prod") : dockerfile.index(" AS dev")]
        assert "ARG REBUILD_STAMP=" in prod
        assert 'LABEL fangorn.rebuild-stamp="${REBUILD_STAMP}"' in prod

    def test_the_ui_dev_stage_carries_it_too(self):
        dockerfile = (_INFRA / "docker" / "ui" / "Dockerfile").read_text()
        dev = dockerfile[dockerfile.index(" AS dev") :]
        assert "ARG REBUILD_STAMP=" in dev
        assert 'LABEL fangorn.rebuild-stamp="${REBUILD_STAMP}"' in dev

    def test_bundle_sh_builds_the_stamped_images_with_it(self, tmp_path):
        root, run = _bundle_checkout(tmp_path)
        result, calls = run("images", "--profile", "lite")
        assert result.returncode == 0, result.stdout + result.stderr
        builds = [line for line in calls if "build " in line]
        for image, target in (("python", "prod"), ("ui", "prod"), ("ui", "dev")):
            stamp = f"--build-arg REBUILD_STAMP={_stamp(image, str(root))}"
            (build,) = [b for b in builds if f"-t fangorn-{image}:{target} " in b]
            assert stamp in build
        (python_dev,) = [b for b in builds if "-t fangorn-python:dev " in b]
        assert "REBUILD_STAMP" not in python_dev
        assert not [b for b in builds if "-base:local" in b and "REBUILD_STAMP" in b]

    def test_bundle_sh_never_ships_an_image_with_another_stamp(self, tmp_path):
        """--skip-build saves images already built, perhaps from another tree."""
        _, run = _bundle_checkout(tmp_path)
        result, calls = run("images", "--skip-build", label="stale")
        assert result.returncode != 0
        assert "fangorn-python:prod carries rebuild stamp 'stale'" in result.stderr
        assert not [c for c in calls if c.startswith("save fangorn-python:prod")]


BUNDLE_DOCKER_STUB = """\
#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$*" in
  *fangorn.rebuild-stamp*)
    case "$*" in *fangorn-python:*) image=python ;; *) image=ui ;; esac
    if [ -n "$STUB_LABEL" ]; then
      echo "$STUB_LABEL"
    else
      sh "$STUB_ROOT/packages/infrastructure/scripts/rebuild-stamp.sh" "$image" "$STUB_ROOT"
    fi ;;
esac
"""


def _bundle_checkout(tmp_path: Path):
    """A copy of the repository bundle.sh images can run in, with docker
    stubbed: builds are logged, and an image's label is the checkout's stamp
    unless the test names another."""
    root = tmp_path / "repo"
    infra = root / "packages" / "infrastructure"
    shutil.copytree(
        _INFRA / "scripts",
        infra / "scripts",
        ignore=shutil.ignore_patterns("__pycache__", "tests"),
    )
    for rel in ("docker", "config"):
        shutil.copytree(_INFRA / rel, infra / rel)
    for rel in (
        "first-party-images.env",
        "operator-versions.env",
        "operator-images.manifest",
        "operator-charts.manifest",
        # The fork's Keycloak Operator files, which _manifest-lib.sh loads too.
        "operator-files.manifest",
    ):
        shutil.copy(_INFRA / rel, infra / rel)
    (infra / "helm" / "fangorn").mkdir(parents=True)
    shutil.copy(_INFRA / "helm/fangorn/values.yaml", infra / "helm/fangorn")
    for rel in ("uv.lock", "package.json", "package-lock.json"):
        shutil.copy(_REPO / rel, root / rel)
    (infra / "scripts" / "fetch-build-inputs.sh").write_text("exit 0\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(BUNDLE_DOCKER_STUB)
    (bindir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"

    def run(*args: str, label: str = ""):
        log.write_text("")
        result = subprocess.run(  # nosec B603 B607
            [
                "bash",
                str(infra / "scripts" / "bundle.sh"),
                *args,
                *("--output-dir", str(tmp_path / "dist")),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            env={
                **os.environ,
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "VERSION_OVERRIDE": "9.9.9",
                "STUB_LOG": str(log),
                "STUB_ROOT": str(root),
                "STUB_LABEL": label,
            },
        )
        return result, log.read_text().splitlines()

    return root, run

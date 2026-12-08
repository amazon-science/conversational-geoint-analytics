"""Rebuilding a prod image on the shipped one ships what a full build of the same
source would, and refuses, inside the build, what only a full build can do.

See docs/deployment/build-from-source.md (Rebuilding on the shipped image).
"""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_REPO = _INFRA.parents[1]
_SCRIPT = _INFRA / "scripts" / "rebuild-from-bundle.sh"
_STAMP = _INFRA / "scripts" / "rebuild-stamp.sh"
_UI_CHECK = _INFRA / "docker" / "ui" / "overlay_check.mjs"
_NODE = shutil.which("node") or "node"
_spec = importlib.util.spec_from_file_location(
    "overlay_source", _INFRA / "docker" / "python" / "overlay_source.py"
)
overlay_source = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(overlay_source)

ROOT_PYPROJECT = """\
[project]
name = "fangorn"
version = "0.0.0"

[tool.uv.workspace]
members = ["src/*"]
"""

XYLEM_PYPROJECT = """\
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "fangorn-xylem"
version = "0.0.0"
dependencies = ["fastapi>=0.115"]

[project.optional-dependencies]
test = ["pytest"]

[project.scripts]
xylem = "fangorn.xylem.main:main"

[project.entry-points."fangorn.servers"]
catalogue = "fangorn.xylem.api.routes:app"

[tool.setuptools.packages.find]
where = ["."]
include = ["fangorn.xylem*"]
exclude = ["fangorn.xylem._experiment*"]

[tool.setuptools.package-data]
"fangorn.xylem" = ["**/*.md", "**/*.yaml", "**/*.sh"]

[tool.uv.sources]
heartwood = { workspace = true }
"""

SOURCE = {
    "fangorn/xylem/__init__.py": "",
    "fangorn/xylem/main.py": "def main(): ...\n",
    "fangorn/xylem/api/__init__.py": "",
    "fangorn/xylem/api/routes.py": "app = 'old routes'\n",
    "fangorn/xylem/old/__init__.py": "",
    "fangorn/xylem/old/thing.py": "deleted in the new source\n",
    "fangorn/xylem/prompts/plan.yaml": "old prompt\n",
    "fangorn/xylem/skills/search/SKILL.md": "old skill\n",
    "fangorn/xylem/_experiment/__init__.py": "",
    "fangorn/xylem/_experiment/eval.py": "research code\n",
}

STAMP_INPUTS = {
    "uv.lock": "lock-a\n",
    "packages/infrastructure/scripts/fetch-build-inputs.sh": "exit 0\n",
    "packages/infrastructure/docker/python/Dockerfile": "FROM python\n",
    "packages/infrastructure/docker/python/Dockerfile.base": "FROM python\n",
    "packages/infrastructure/docker/build-sources.sh": "exit 0\n",
    "packages/infrastructure/docker/ca/README.md": "CAs\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def _project(root: Path) -> Path:
    _write(root, {"pyproject.toml": ROOT_PYPROJECT})
    _write(root / "src" / "xylem", {"pyproject.toml": XYLEM_PYPROJECT, **SOURCE})
    return root


def _stamp_of(tree: Path) -> str:
    result = subprocess.run(  # nosec B603 B607
        ["sh", str(_STAMP), "python", str(tree)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return result.stdout.strip()


@pytest.fixture
def image(tmp_path: Path) -> Path:
    """/app of the shipped image: the source it was built from."""
    return _project(tmp_path / "app")


@pytest.fixture(scope="module")
def venv_with_pip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A virtualenv with pip, as the overlay's ensurepip leaves the image's."""
    directory = tmp_path_factory.mktemp("template") / "venv"
    subprocess.run(  # nosec B603
        [sys.executable, "-m", "venv", str(directory)], check=True, timeout=300
    )
    return directory


@pytest.fixture
def site(image: Path, venv_with_pip: Path, tmp_path: Path) -> Path:
    """The site-packages of a venv with the image's xylem wheel installed, and
    bytecode an earlier import left that RECORD doesn't list.

    The bytecode carries the running interpreter's tag, as an import would
    write it: pip removes the stray bytecode of its own interpreter only, so a
    fixed tag would survive the rebuild on any other Python.
    """
    venv = tmp_path / "venv"
    shutil.copytree(venv_with_pip, venv, symlinks=True)
    wheel = overlay_source.build_wheel(image / "src" / "xylem", tmp_path / "build")
    overlay_source.install([wheel], str(venv / "bin" / "python"))
    (directory,) = venv.glob("lib/python3.*/site-packages")
    bytecode = f"fangorn/xylem/old/__pycache__/thing.{sys.implementation.cache_tag}.pyc"
    _write(directory, {bytecode: "pyc"})
    return directory


@pytest.fixture
def new(tmp_path: Path) -> Path:
    """A checkout of the same release, with the stamp's inputs."""
    tree = _project(tmp_path / "checkout")
    _write(tree, STAMP_INPUTS)
    target = tree / "packages/infrastructure/scripts/rebuild-stamp.sh"
    shutil.copy(_STAMP, target)
    return tree


def _rebuild(new: Path, image: Path, site: Path, stamp: str | None = None):
    shipped = _stamp_of(new) if stamp is None else stamp
    python = str(site.parents[2] / "bin" / "python")
    return overlay_source.rebuild(new, shipped, image, site, python)


def _installed(site: Path) -> set[str]:
    """xylem's installed files, without its metadata."""
    return {
        str(path.relative_to(site))
        for path in (site / "fangorn" / "xylem").rglob("*")
        if path.is_file()
    }


class TestTheBuiltWheelShips:
    def test_a_source_change_replaces_the_installed_file(self, new, image, site):
        (new / "src/xylem/fangorn/xylem/api/routes.py").write_text(
            "app = 'new routes'\n"
        )
        assert _rebuild(new, image, site) == []
        assert (
            site / "fangorn/xylem/api/routes.py"
        ).read_text() == "app = 'new routes'\n"
        assert (image / "src/xylem/fangorn/xylem/api/routes.py").read_text() == (
            "app = 'new routes'\n"
        )

    def test_a_new_package_data_file_ships(self, new, image, site):
        _write(
            new / "src/xylem", {"fangorn/xylem/skills/report/SKILL.md": "new skill\n"}
        )
        _write(new / "src/xylem", {"fangorn/xylem/prompts/extra.yaml": "new prompt\n"})
        assert _rebuild(new, image, site) == []
        assert (
            site / "fangorn/xylem/skills/report/SKILL.md"
        ).read_text() == "new skill\n"
        assert (site / "fangorn/xylem/prompts/extra.yaml").exists()

    def test_a_new_subpackage_ships(self, new, image, site):
        _write(
            new / "src/xylem",
            {"fangorn/xylem/jobs/__init__.py": "", "fangorn/xylem/jobs/run.py": ""},
        )
        assert _rebuild(new, image, site) == []
        assert (site / "fangorn/xylem/jobs/run.py").exists()

    def test_what_the_packaging_rules_exclude_stays_out(self, new, image, site):
        _write(
            new / "src/xylem",
            {"fangorn/xylem/_experiment/tracking.py": "more research\n"},
        )
        assert _rebuild(new, image, site) == []
        assert not (site / "fangorn/xylem/_experiment").exists()

    def test_a_deleted_subpackage_leaves_nothing_behind(self, new, image, site):
        shutil.rmtree(new / "src/xylem/fangorn/xylem/old")
        assert _rebuild(new, image, site) == []
        assert not (site / "fangorn/xylem/old").exists()

    def test_the_new_record_lists_the_new_files_and_the_kept_script(
        self, new, image, site
    ):
        _write(new / "src/xylem", {"fangorn/xylem/api/added.py": ""})
        assert _rebuild(new, image, site) == []
        (record,) = site.glob("fangorn_xylem-*.dist-info/RECORD")
        listed = {row[0] for row in csv.reader(record.open()) if row}
        assert "fangorn/xylem/api/added.py" in listed
        assert "../../../bin/xylem" in listed
        assert {p for p in listed if not p.startswith(("..", "fangorn_xylem-"))} == (
            _installed(site)
        )

    def test_installed_files_keep_their_mode(self, new, image, site):
        script = new / "src/xylem/fangorn/xylem/prompts/run.sh"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        build_umask = os.umask(0o022)
        try:
            assert _rebuild(new, image, site) == []
        finally:
            os.umask(build_umask)
        assert (site / "fangorn/xylem/prompts/run.sh").stat().st_mode & 0o777 == 0o755
        assert (site / "fangorn/xylem/main.py").stat().st_mode & 0o777 == 0o644

    def test_stale_build_output_in_the_checkout_does_not_ship(self, new, image, site):
        """setuptools builds the wheel from build/lib, so a module left there by an
        earlier build would come back."""
        shutil.rmtree(new / "src/xylem/fangorn/xylem/old")
        _write(new / "src/xylem/build/lib", {"fangorn/xylem/old/thing.py": "stale\n"})
        _write(
            new / "src/xylem/dist", {"fangorn_xylem-0.0.0-py3-none-any.whl": "stale"}
        )
        _write(
            new / "src/xylem/fangorn_xylem.egg-info",
            {"SOURCES.txt": "fangorn/xylem/old/thing.py"},
        )
        assert _rebuild(new, image, site) == []
        assert not (site / "fangorn/xylem/old").exists()

    def test_the_installed_files_are_the_wheels(self, new, image, site, tmp_path):
        _write(
            new / "src/xylem", {"fangorn/xylem/skills/report/SKILL.md": "new skill\n"}
        )
        shutil.rmtree(new / "src/xylem/fangorn/xylem/old")
        assert _rebuild(new, image, site) == []
        wheel = overlay_source.build_wheel(new / "src" / "xylem", tmp_path / "again")
        with zipfile.ZipFile(wheel) as archive:
            shipped = {n for n in archive.namelist() if ".dist-info/" not in n}
        assert _installed(site) == shipped


REFUSALS = {
    "the supported Python": (
        "src/xylem/pyproject.toml",
        'version = "0.0.0"\n',
        'version = "0.0.0"\nrequires-python = ">=3.14"\n',
        "src/xylem changes its name, dependencies, extras or Python version",
    ),
    "a build constraint the image doesn't meet": (
        "pyproject.toml",
        "[tool.uv.workspace]\n",
        '[tool.uv]\nbuild-constraint-dependencies = ["setuptools==1.0"]\n\n'
        "[tool.uv.workspace]\n",
        "pyproject.toml needs setuptools==1.0 to build; the image has setuptools ",
    ),
    "a dependency": (
        "src/xylem/pyproject.toml",
        '"fastapi>=0.115"',
        '"fastapi>=0.116"',
        "src/xylem changes its name, dependencies, extras or Python version",
    ),
    "an optional dependency": (
        "src/xylem/pyproject.toml",
        'test = ["pytest"]',
        'test = ["pytest", "hypothesis"]',
        "src/xylem changes its name, dependencies, extras or Python version",
    ),
    "a console script": (
        "src/xylem/pyproject.toml",
        'xylem = "fangorn.xylem.main:main"',
        'xylem = "fangorn.xylem.api.routes:main"',
        "src/xylem changes its console scripts or entry points",
    ),
    "an entry point": (
        "src/xylem/pyproject.toml",
        'catalogue = "fangorn.xylem.api.routes:app"',
        'catalogue = "fangorn.xylem.main:app"',
        "src/xylem changes its console scripts or entry points",
    ),
    "a uv source": (
        "src/xylem/pyproject.toml",
        "heartwood = { workspace = true }",
        'heartwood = { path = "../heartwood" }',
        "src/xylem/pyproject.toml changes [tool.uv.sources]",
    ),
    "the uv workspace": (
        "pyproject.toml",
        'members = ["src/*"]',
        'members = ["src/*", "packages/*"]',
        "pyproject.toml changes [tool.uv.workspace]",
    ),
    "an unmet build requirement": (
        "src/xylem/pyproject.toml",
        'requires = ["setuptools>=61"]',
        'requires = ["setuptools>=999"]',
        "src/xylem/pyproject.toml needs setuptools>=999 to build; the image has "
        "setuptools ",
    ),
    "a build requirement the image lacks": (
        "src/xylem/pyproject.toml",
        'requires = ["setuptools>=61"]',
        'requires = ["setuptools>=61", "hatch-vcs"]',
        "src/xylem/pyproject.toml needs hatch-vcs to build; the image has none",
    ),
    "another build backend": (
        "src/xylem/pyproject.toml",
        'build-backend = "setuptools.build_meta"',
        'build-backend = "hatchling.build"',
        "src/xylem/pyproject.toml builds with hatchling.build, not "
        "setuptools.build_meta",
    ),
}


class TestRefusals:
    @pytest.mark.parametrize("change", sorted(REFUSALS))
    def test_a_change_to_what_gets_installed_is_refused(self, change, new, image, site):
        rel, old, changed, problem = REFUSALS[change]
        before = {p: p.read_bytes() for p in site.rglob("*") if p.is_file()}
        path = new / rel
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, changed))
        problems = _rebuild(new, image, site)
        assert [p for p in problems if p.startswith(problem)], problems
        assert {p: p.read_bytes() for p in site.rglob("*") if p.is_file()} == before

    @pytest.mark.parametrize(
        "rel",
        [
            "packages/roots/geospatial/science/fangorn/roots/geospatial/science/kde.py",
            "packages/roots/mlops/fangorn/roots/mlops/predictor/app.py",
        ],
    )
    def test_a_change_to_code_the_predictor_shares_is_refused(
        self, rel, new, image, site
    ):
        tree = next(
            t for t in overlay_source.PREDICTOR_SOURCES if rel.startswith(f"{t}/")
        )
        for root in (image, new):
            _write(root, {rel: "def fit(): ...\n"})
        assert _rebuild(new, image, site) == []
        (new / rel).write_text("def fit(): return 1\n")
        _write(new, {f"{tree}/added.py": ""})
        assert _rebuild(new, image, site) == [
            f"{tree} differs from the shipped image's ({tree}/added.py, {rel}); the "
            "predictor image runs it too, so it needs the full build"
        ]

    def test_every_image_that_copies_platform_source_is_guarded_or_named(self):
        """An image other than fangorn-python that bakes platform source would
        run code the rebuild doesn't reach. The predictor's is guarded; these
        are the named exceptions."""
        exceptions = {
            # The image the rebuild rebuilds, and its dependency base.
            "python/Dockerfile": {"src", "packages/roots"},
            "python/Dockerfile.base": {
                "packages/roots/geospatial/science/pyproject.toml"
            },
            # The developer toolbox, which runs no platform service.
            "dev/Dockerfile": {
                *(f"src/{p}/pyproject.toml" for p in ("heartwood", "warden")),
                *(f"src/{p}/pyproject.toml" for p in ("entmoot", "xylem", "roots")),
                *(
                    f"packages/roots/{p}/pyproject.toml"
                    for p in ("platform", "connectors", "text", "geospatial", "mlops")
                ),
                "packages/roots/geospatial/science/pyproject.toml",
                "src",
            },
            # A heartwood change reaches it only through a full rebuild of the
            # image, as the guide says.
            "spark/Dockerfile": {"src/heartwood"},
        }
        guarded = set(overlay_source.PREDICTOR_SOURCES)
        seen = {}
        for dockerfile in sorted((_INFRA / "docker").glob("*/Dockerfile*")):
            if dockerfile.suffix == ".overlay":
                continue
            copied = {
                source.rstrip("/")
                for instruction in _instructions(dockerfile)
                if instruction.startswith("COPY") and "--from=" not in instruction
                for source in instruction.split()[1:-1]
                if source in ("src", "packages/roots")
                or source.startswith(("src/", "packages/roots/"))
            }
            if copied:
                seen[dockerfile.relative_to(_INFRA / "docker").as_posix()] = copied
        assert seen.pop("predictor/Dockerfile") == guarded
        assert seen == exceptions

    def test_parsed_requirements_compare_equal_however_they_are_written(self):
        written = (
            "Name: Xylem\nRequires-Dist: fastapi >= 0.115\nRequires-Python: >= 3.13\n"
        )
        built = "Name: xylem\nRequires-Dist: fastapi>=0.115\nRequires-Python: >=3.13\n"
        assert overlay_source._requirements(written) == overlay_source._requirements(
            built
        )
        newer = built.replace(">=3.13", ">=3.14")
        assert overlay_source._requirements(newer) != overlay_source._requirements(
            built
        )

    def test_an_image_without_packaging_is_refused_by_name(self, new):
        overlay = _INFRA / "docker" / "python" / "overlay_source.py"
        result = subprocess.run(  # nosec B603
            [
                sys.executable,
                "-c",
                "import runpy, sys; sys.modules['packaging'] = None; "
                "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')",
                str(overlay),
                str(new),
                "stamp",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 1, result.stderr
        assert (
            "  - the image's Python has no packaging module, which the rebuild needs"
            in result.stderr
        )

    def test_the_prod_venv_has_what_the_rebuild_builds_with(self):
        """The rebuild runs on the prod image's venv, which installs the prod
        Dockerfile's packages with no dev groups. It needs setuptools that meets
        every build requirement and the build constraint, and packaging."""
        dockerfile = (_INFRA / "docker" / "python" / "Dockerfile").read_text()
        sync = re.search(
            r"uv sync --frozen --no-editable(.*?)--no-dev --extra (\w+)",
            dockerfile.replace("\\\n", " "),
            re.S,
        )
        assert sync, "the prod stage's uv sync moved"
        packages, extra = re.findall(r"--package (\S+)", sync.group(1)), sync.group(2)
        installed = {}
        for package in packages:
            pyproject = next(
                p
                for glob in overlay_source.PROJECT_GLOBS
                for p in _REPO.glob(glob)
                if tomllib.loads(p.read_text())["project"]["name"] == package
            )
            extras = tomllib.loads(pyproject.read_text())["project"].get(
                "optional-dependencies", {}
            )
            exported = subprocess.run(  # nosec B603 B607
                [
                    *("uv", "export", "--frozen", "--no-dev", "--no-hashes"),
                    *("--no-emit-workspace", "--no-header", "--package", package),
                    *(("--extra", extra) if extra in extras else ()),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=_REPO,
                check=True,
            ).stdout
            for line in exported.splitlines():
                name, _, version = line.split(";")[0].strip().partition("==")
                if version:
                    installed[name] = version.strip()
        assert "packaging" in installed
        setuptools = installed.get("setuptools")
        assert setuptools, "the prod venv would have no setuptools to build with"
        root = tomllib.loads((_REPO / "pyproject.toml").read_text())
        specs = root["tool"]["uv"]["build-constraint-dependencies"] + [
            spec
            for p in _REPO.glob("src/*/pyproject.toml")
            for spec in tomllib.loads(p.read_text())["build-system"]["requires"]
        ]
        for spec in specs:
            requirement = overlay_source.Requirement(spec)
            assert requirement.name != "setuptools" or (
                requirement.specifier.contains(setuptools)
            ), spec

    def test_the_platform_wheels_build_with_the_locked_setuptools(self):
        lock = tomllib.loads((_REPO / "uv.lock").read_text())
        (locked,) = [p["version"] for p in lock["package"] if p["name"] == "setuptools"]
        root = tomllib.loads((_REPO / "pyproject.toml").read_text())
        assert root["tool"]["uv"]["build-constraint-dependencies"] == [
            f"setuptools=={locked}"
        ]
        assert lock["manifest"]["build-constraints"] == [
            {"name": "setuptools", "specifier": f"=={locked}"}
        ]
        for pyproject in sorted(_REPO.glob("src/*/pyproject.toml")):
            (spec,) = tomllib.loads(pyproject.read_text())["build-system"]["requires"]
            assert overlay_source.Requirement(spec).specifier.contains(locked), (
                pyproject
            )

    def test_a_new_project_is_refused(self, new, image, site):
        _write(new / "src/extra", {"pyproject.toml": '[project]\nname = "x"\n'})
        assert _rebuild(new, image, site) == ["src/extra is a package the image lacks"]

    def test_a_removed_project_is_refused(self, new, image, site):
        shutil.rmtree(new / "src/xylem")
        assert _rebuild(new, image, site) == ["src/xylem is gone from the new source"]

    def test_a_changed_stamp_input_is_refused(self, new, image, site):
        shipped = _stamp_of(new)
        (new / "uv.lock").write_text("lock-b\n")
        (problem,) = _rebuild(new, image, site, shipped)
        assert problem.startswith("one of these differs from the shipped image's: ")
        assert "uv.lock" in problem
        assert "packages/infrastructure/docker/python/Dockerfile" in problem

    def test_an_image_without_a_stamp_is_refused(self, new, image, site):
        assert _rebuild(new, image, site, "") == [
            "the shipped image has no fangorn.rebuild-stamp label"
        ]

    def test_the_refusal_names_every_problem_and_the_full_build(
        self, new, capsys, monkeypatch
    ):
        monkeypatch.setattr(
            overlay_source, "rebuild", lambda new, shipped: ["one", "two"]
        )
        assert overlay_source.main(["overlay_source.py", str(new), "stamp"]) == 1
        err = capsys.readouterr().err
        assert "  - one\n  - two\n" in err
        assert "docs/deployment/build-from-source.md" in err

    def test_main_takes_only_the_tree_and_the_stamp(self, new):
        assert overlay_source.main(["overlay_source.py", str(new)]) == 2


def _instructions(dockerfile: Path) -> list[str]:
    text = dockerfile.read_text().replace("\\\n", " ")
    return [" ".join(line.split()) for line in text.splitlines() if line[:1].isupper()]


class TestPythonOverlayDockerfile:
    overlay = _instructions(_INFRA / "docker" / "python" / "Dockerfile.overlay")

    def test_the_first_step_runs_the_overlay_as_root_on_the_build_context(self):
        runs = [i for i in self.overlay if i.startswith(("RUN", "USER"))]
        assert runs[0] == "USER root"
        assert runs[1].startswith("RUN --mount=type=bind,target=/tmp/overlay ")
        assert (
            "/app/.venv/bin/python "
            "/tmp/overlay/packages/infrastructure/docker/python/overlay_source.py "
            '/tmp/overlay "${SHIPPED_STAMP}"'
        ) in runs[1]

    def test_it_switches_back_to_the_fangorn_user(self):
        users = [i for i in self.overlay if i.startswith("USER")]
        assert users[-1] == "USER fangorn"
        prod = _instructions(_INFRA / "docker" / "python" / "Dockerfile")
        stage = prod[prod.index("FROM ${PYTHON_IMAGE}:3.13-slim AS prod") :]
        assert next(i for i in stage if i.startswith("USER")) == users[-1]

    def test_pip_is_installed_and_gone_again_in_the_one_step(self):
        """The rebuilt image carries no pip, as the prod image doesn't."""
        pip = [i for i in self.overlay if "pip" in i]
        assert len(pip) == 1, pip
        (step,) = pip
        assert step.startswith("RUN --mount=type=bind,target=/tmp/overlay ")
        ensure = step.index("/app/.venv/bin/python -m ensurepip")
        overlay = step.index("overlay_source.py")
        uninstall = step.index("&& /app/.venv/bin/python -m pip uninstall -y pip")
        assert ensure < overlay < uninstall
        assert step.endswith("pip uninstall -y pip")

    def test_it_runs_the_prod_builds_duckdb_extension_check(self):
        prod = _instructions(_INFRA / "docker" / "python" / "Dockerfile")
        (check,) = [i for i in prod if "load_extension" in i]
        assert check in self.overlay
        assert self.overlay.index(check) > self.overlay.index(
            next(i for i in self.overlay if "overlay_source.py" in i)
        )


# docker stub: every call is logged so a test sees the real arguments. `image
# inspect` answers the platform and the stamp label; nothing is built.
DOCKER_STUB = """\
#!/bin/sh
echo "$*" >> "$DOCKER_LOG"
case " $STUB_MISSING " in
  *" $3 "*) [ "$1 $2" = "image inspect" ] && [ $# -eq 3 ] && exit 1 ;;
esac
case "$*" in
  "context show") echo desktop-linux ;;
  *arm64*"{{.Os}}/{{.Architecture}}"*) echo linux/arm64 ;;
  *"{{.Os}}/{{.Architecture}}"*) echo linux/amd64 ;;
  *other-release*fangorn.rebuild-stamp*) echo another-stamp ;;
  *fangorn.rebuild-stamp*) echo "$STUB_STAMP" ;;
esac
"""


SUDO_STUB = """\
#!/bin/sh
echo "sudo $*" >> "$DOCKER_LOG"
"""


def _wrapper(
    tmp_path: Path, *args: str, missing: str = "", stamp: str = "abc123"
) -> tuple[subprocess.CompletedProcess, list[str]]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, stub in (("docker", DOCKER_STUB), ("sudo", SUDO_STUB)):
        (bindir / name).write_text(stub)
        (bindir / name).chmod(0o755)
    log = tmp_path / "docker.log"
    log.touch()
    result = subprocess.run(  # nosec B603
        [str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "DOCKER_LOG": str(log),
            "STUB_STAMP": stamp,
            "STUB_MISSING": missing,
        },
    )
    return result, log.read_text().splitlines()


class TestWrapper:
    def test_needs_the_image_the_base_and_the_tag(self, tmp_path):
        result, calls = _wrapper(tmp_path, "--image", "python", "--base", "x")
        assert result.returncode != 0
        assert "--image, --base and --tag are required" in result.stderr
        assert calls == []

    def test_an_unknown_image_is_refused(self, tmp_path):
        result, calls = _wrapper(
            tmp_path, "--image", "flink", "--base", "b", "--tag", "t"
        )
        assert result.returncode != 0
        assert "--image must be" in result.stderr
        assert calls == []

    def test_help_prints_the_usage(self, tmp_path):
        result, _ = _wrapper(tmp_path, "--help")
        assert result.returncode == 0
        assert result.stdout.startswith("Rebuild a prod image")
        assert "Usage: rebuild-from-bundle.sh --image python" in result.stdout
        assert "set -euo" not in result.stdout

    def test_one_offline_build_with_the_shipped_stamp_and_nothing_before_it(
        self, tmp_path
    ):
        result, calls = _wrapper(
            tmp_path, "--image", "python", "--base", "shipped:1", "--tag", "site:2"
        )
        assert result.returncode == 0, result.stderr
        assert [
            c.split()[0] for c in calls if not c.startswith(("image ", "context "))
        ] == ["buildx"]
        assert calls[-1] == (
            "buildx build --builder desktop-linux --load --network none --progress plain "
            "--platform linux/amd64 "
            f"-f {_INFRA}/docker/python/Dockerfile.overlay "
            "--build-arg BASE_IMAGE=shipped:1 --build-arg SHIPPED_STAMP=abc123 "
            f"-t site:2 {_REPO}"
        )

    @pytest.mark.parametrize(
        "args",
        [
            ("--image", "python", "--base", "py:old", "--tag", "t:2"),
            ("--image", "ui", "--base", "ui:old", "--deps", "dev:old", "--tag", "t:2"),
        ],
    )
    def test_an_unstamped_image_is_refused_before_the_build(self, args, tmp_path):
        result, calls = _wrapper(tmp_path, *args, stamp="")
        assert result.returncode == 1
        refusal = overlay_source.stamp_problems(tmp_path, "")[0]
        assert result.stderr == (
            "Can't rebuild on top of the shipped image:\n"
            f"  - {refusal}\n"
            "These changes need the full image build, against your package "
            "mirrors. See docs/deployment/build-from-source.md.\n"
        )
        assert not [c for c in calls if c.startswith("buildx ")]

    def test_a_missing_image_in_a_registry_is_pulled(self, tmp_path):
        base = "registry.example.com/fangorn/fangorn-prod-python:prod"
        result, calls = _wrapper(
            tmp_path, "--image", "python", "--base", base, "--tag", "t:2", missing=base
        )
        assert result.returncode == 0, result.stderr
        assert calls[:2] == [f"image inspect {base}", f"pull {base}"]

    def test_a_missing_local_image_is_never_pulled(self, tmp_path):
        result, calls = _wrapper(
            tmp_path,
            *("--image", "python", "--base", "fangorn-python:prod", "--tag", "t:2"),
            missing="fangorn-python:prod",
        )
        assert result.returncode != 0
        assert "fangorn-python:prod isn't loaded and names no registry" in result.stderr
        assert calls == ["image inspect fangorn-python:prod"]

    def test_import_k3s_imports_the_new_tag(self, tmp_path):
        result, calls = _wrapper(
            tmp_path,
            *("--image", "python", "--base", "b:1", "--tag", "t:2", "--import-k3s"),
        )
        assert result.returncode == 0, result.stderr
        # The two sides of the pipe start together, so their order isn't fixed.
        assert sorted(calls[-2:]) == ["save t:2", "sudo k3s ctr images import -"]

    def test_push_pushes_the_new_tag(self, tmp_path):
        result, calls = _wrapper(
            tmp_path, "--image", "python", "--base", "b:1", "--tag", "t:2", "--push"
        )
        assert result.returncode == 0, result.stderr
        assert calls[-1] == "push t:2"

    @pytest.mark.parametrize(
        ("variables", "options"),
        [
            (
                ("IMAGE=ui", "BASE=b", "DEPS=d", "TAG=t", "PUSH=1", "IMPORT_K3S=1"),
                "--image ui --base b --deps d --tag t --push --import-k3s",
            ),
            (
                ("IMAGE=python", "BASE=b", "TAG=t", "PUSH=0", "IMPORT_K3S=0"),
                "--image python --base b --tag t",
            ),
            (("IMAGE=python", "BASE=b", "TAG=t"), "--image python --base b --tag t"),
        ],
    )
    def test_the_make_target_passes_the_options_it_is_given(self, variables, options):
        result = subprocess.run(  # nosec B603 B607
            ["make", "-n", "-s", "rebuild-from-bundle", *variables],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=_REPO,
            check=True,
        )
        command = " ".join(result.stdout.replace("\\\n", " ").split())
        assert command == (
            f"./packages/infrastructure/scripts/rebuild-from-bundle.sh {options}"
        )


UI_PACKAGES = {
    "package.json": {
        "name": "fangorn",
        "workspaces": ["packages/ui/*"],
        "devDependencies": {"typescript": "5.9.3"},
    },
    "packages/ui/app/package.json": {
        "name": "chat-workbench-ui",
        "version": "0.1.0",
        "scripts": {"build": "next build"},
        "dependencies": {"next": "16.4.3"},
    },
    "packages/ui/core/package.json": {
        "name": "@fangorn/core",
        "version": "0.1.0",
        "dependencies": {},
    },
}
UI_LOCK = {
    "lockfileVersion": 3,
    "packages": {
        "": {"name": "fangorn", "workspaces": ["packages/ui/*"]},
        "packages/ui/app": {
            "name": "chat-workbench-ui",
            "version": "0.1.0",
            "dependencies": {"next": "16.4.3"},
        },
        "packages/ui/app/node_modules/nanoid": {"version": "3.3.11"},
        "packages/ui/core": {"name": "@fangorn/core", "version": "0.1.0"},
        "node_modules/@fangorn/core": {"resolved": "packages/ui/core", "link": True},
    },
}
UI_STAMP_INPUTS = {
    "packages/infrastructure/docker/ui/Dockerfile": "FROM node\n",
    "packages/infrastructure/docker/ui/Dockerfile.base": "FROM node\n",
    "packages/infrastructure/docker/build-sources.sh": "exit 0\n",
    "packages/infrastructure/docker/ca/README.md": "CAs\n",
}


@pytest.fixture
def ui_tree(tmp_path: Path) -> Path:
    """A checkout of the same release as the shipped UI images."""
    tree = tmp_path / "checkout"
    for rel, data in UI_PACKAGES.items():
        _write(tree, {rel: json.dumps(data, indent=2)})
    _write(
        tree, {"package-lock.json": json.dumps(UI_LOCK, indent=2), **UI_STAMP_INPUTS}
    )
    (tree / "packages/infrastructure/scripts").mkdir(parents=True)
    shutil.copy(_STAMP, tree / "packages/infrastructure/scripts/rebuild-stamp.sh")
    return tree


@pytest.fixture
def ui_deps(ui_tree: Path, tmp_path: Path) -> Path:
    """/opt/ui-deps of the shipped fangorn-ui:dev."""
    directory = tmp_path / "ui-deps"
    directory.mkdir()
    for name in ("package.json", "package-lock.json"):
        shutil.copy(ui_tree / name, directory / name)
    return directory


def _ui_stamp(tree: Path) -> str:
    result = subprocess.run(  # nosec B603 B607
        ["sh", str(_STAMP), "ui", str(tree)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return result.stdout.strip()


def _ui_check(tree: Path, deps: Path, stamp: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603
        [_NODE, str(_UI_CHECK), str(tree), str(deps), stamp],
        capture_output=True,
        text=True,
        timeout=60,
    )


def _edit_json(path: Path, **fields) -> None:
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, **fields}, indent=2))


def _ui_refusal(tree: Path, deps: Path, change: str) -> None:
    if change == "bin":
        _edit_json(tree / "packages/ui/app/package.json", bin={"wb": "cli.js"})
    elif change == "a dependency the lockfile lacks":
        app = tree / "packages/ui/app/package.json"
        _edit_json(app, dependencies={"next": "16.4.3", "left-pad": "1.3.0"})
    elif change == "workspaces":
        _edit_json(tree / "package.json", workspaces=["packages/ui/*", "tools/*"])
    elif change == "a manifest gone":
        (tree / "packages/ui/core/package.json").unlink()
    elif change == "a new workspace package":
        _write(tree, {"packages/ui/maps/package.json": '{"name": "@fangorn/maps"}'})
    elif change == "a relocked lockfile":
        _edit_json(tree / "package-lock.json", lockfileVersion=4)
    elif change == "a deps image from another release":
        _edit_json(deps / "package-lock.json", lockfileVersion=2)


UI_REFUSALS = {
    "bin": [
        "packages/ui/app/package.json changes bin from package-lock.json",
    ],
    "a dependency the lockfile lacks": [
        "packages/ui/app/package.json changes dependencies from package-lock.json",
    ],
    "workspaces": [
        "one of these differs from the shipped image's: package.json, ",
        "package.json differs from the one the deps image's node_modules came from",
    ],
    "a manifest gone": [
        "packages/ui/core/package.json is gone from the new source",
    ],
    "a new workspace package": [
        "packages/ui/maps is a package the deps image lacks",
    ],
    "a relocked lockfile": [
        "one of these differs from the shipped image's: ",
        "package-lock.json differs from the one the deps image's node_modules came",
    ],
    "a deps image from another release": [
        "package-lock.json differs from the one the deps image's node_modules came",
    ],
}


class TestUiGuard:
    def test_the_same_release_passes(self, ui_tree, ui_deps):
        result = _ui_check(ui_tree, ui_deps, _ui_stamp(ui_tree))
        assert result.returncode == 0, result.stderr

    def test_a_changed_package_script_passes(self, ui_tree, ui_deps):
        stamp = _ui_stamp(ui_tree)
        app = ui_tree / "packages/ui/app/package.json"
        _edit_json(app, scripts={"build": "next build --debug"})
        assert _ui_check(ui_tree, ui_deps, stamp).returncode == 0

    @pytest.mark.parametrize("change", sorted(UI_REFUSALS))
    def test_a_change_to_what_gets_installed_is_refused(self, change, ui_tree, ui_deps):
        stamp = _ui_stamp(ui_tree)
        _ui_refusal(ui_tree, ui_deps, change)
        result = _ui_check(ui_tree, ui_deps, stamp)
        assert result.returncode == 1
        problems = [
            line[4:] for line in result.stderr.splitlines() if line[:4] == "  - "
        ]
        for expected in UI_REFUSALS[change]:
            assert [p for p in problems if p.startswith(expected)], problems
        assert len(problems) == len(UI_REFUSALS[change]), problems
        assert "See docs/deployment/build-from-source.md." in result.stderr

    def test_an_image_without_a_stamp_is_refused(self, ui_tree, ui_deps):
        result = _ui_check(ui_tree, ui_deps, "")
        assert (
            "  - the shipped image has no fangorn.rebuild-stamp label" in result.stderr
        )

    def test_it_takes_the_tree_the_manifests_and_the_stamp(self, ui_tree):
        result = subprocess.run(  # nosec B603
            [_NODE, str(_UI_CHECK), str(ui_tree)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 2


def _stage(instructions: list[str], start: str, end: str | None = None) -> list[str]:
    """The instructions from the FROM line `start` up to the next FROM `end`."""
    begin = instructions.index(start)
    stop = instructions.index(end, begin) if end else len(instructions)
    return instructions[begin:stop]


_PACKAGE_MANAGER = re.compile(
    r"\b(npm (ci|install|i|add|update)|npx|yarn|pnpm|apk|apt|apt-get|pip3?|uv)\b"
)


class TestUiOverlayDockerfile:
    overlay = _instructions(_INFRA / "docker" / "ui" / "Dockerfile.overlay")
    prod = _instructions(_INFRA / "docker" / "ui" / "Dockerfile")
    builder = _stage(overlay, "FROM checked AS builder", "FROM checked")
    final = _stage(overlay, "FROM checked")
    prod_builder = _stage(
        prod, "FROM runtime-base AS builder", "FROM runtime-base AS prod"
    )
    prod_stage = _stage(prod, "FROM runtime-base AS prod", "FROM runtime-base AS dev")
    dev_stage = _stage(prod, "FROM runtime-base AS dev")

    def test_it_runs_no_package_manager(self):
        runs = [i for i in self.overlay if i.startswith("RUN")]
        assert not [r for r in runs if _PACKAGE_MANAGER.search(r)], runs
        assert "RUN npm run build" in runs

    def test_the_check_runs_first_and_every_stage_waits_for_it(self):
        froms = [i for i in self.overlay if i.startswith("FROM")]
        assert froms == [
            "FROM ${DEPS_IMAGE} AS deps",
            "FROM ${BASE_IMAGE} AS checked",
            "FROM checked AS builder",
            "FROM checked",
        ]
        (check,) = [
            i for i in _stage(self.overlay, froms[1], froms[2]) if i[:3] == "RUN"
        ]
        assert "overlay_check.mjs /tmp/overlay /tmp/deps" in check
        assert (
            "--mount=type=bind,from=deps,source=/opt/ui-deps,target=/tmp/deps" in check
        )

    def test_the_dev_image_carries_what_the_overlay_takes_from_it(self):
        assert (
            "COPY --from=deps /app/package.json /app/package-lock.json /opt/ui-deps/"
            in self.dev_stage
        )
        assert (
            "COPY --from=deps --chown=nextjs:nodejs /app/node_modules ./node_modules"
            in self.dev_stage
        )
        assert "COPY --from=deps /app/node_modules ./node_modules" in self.builder

    def test_it_copies_the_sources_and_sets_the_env_as_the_prod_builder_does(self):
        def inputs(stage: list[str]) -> list[str]:
            return [
                i for i in stage if i.startswith(("COPY packages/", "ENV", "WORKDIR"))
            ]

        assert inputs(self.builder) == inputs(self.prod_builder)

    def test_the_env_it_inherits_from_the_prod_image_does_not_change_the_build(self):
        """The builder starts from the shipped image, so it also has the prod
        stage's env, which the prod builder doesn't: `next build` sets
        NODE_ENV=production itself and reads neither PORT nor HOSTNAME."""
        inherited = [i for i in self.prod_stage if i.startswith("ENV")]
        assert inherited == [
            "ENV NODE_ENV=production",
            "ENV PORT=3000",
            'ENV HOSTNAME="0.0.0.0"',
        ]

    def test_the_builder_starts_from_an_empty_app_directory(self):
        delete = "RUN find /app -mindepth 1 -delete"
        assert self.builder.index(delete) < self.builder.index(
            "COPY --from=deps /app/node_modules ./node_modules"
        )

    def test_the_shipped_image_runs_the_prod_builders_node(self):
        assert self.prod_builder[0] == "FROM runtime-base AS builder"
        assert self.prod_stage[0] == "FROM runtime-base AS prod"
        assert "WORKDIR /app" in self.prod_stage

    def test_it_lays_out_the_app_as_the_prod_image_does(self):
        def app(stage: list[str]) -> list[str]:
            return [
                i for i in stage if i.startswith(("COPY --from=builder", "RUN chmod"))
            ]

        assert app(self.final) == app(self.prod_stage)
        assert self.final.index("RUN find /app -mindepth 1 -delete") < self.final.index(
            app(self.final)[0]
        )

    def test_it_switches_back_to_the_prod_user(self):
        users = [i for i in self.final if i.startswith("USER")]
        assert users == [next(i for i in self.prod_stage if i.startswith("USER"))]

    def test_next_build_needs_no_network(self):
        """next/font/google downloads fonts during `next build`."""
        sources = [
            path
            for package in ("app", "core", "react", "plugins")
            for path in (_REPO / "packages/ui" / package).rglob("*")
            if path.suffix in {".ts", ".tsx", ".js", ".mjs", ".jsx"}
            and "node_modules" not in path.parts
            and ".next" not in path.parts
        ]
        assert sources
        imports = re.compile(r"""["']next/font/google["']""")
        assert not [p for p in sources if imports.search(p.read_text())]


class TestUiWrapper:
    def test_ui_needs_the_dev_image(self, tmp_path):
        result, calls = _wrapper(tmp_path, "--image", "ui", "--base", "b", "--tag", "t")
        assert result.returncode != 0
        assert "--image ui needs --deps" in result.stderr
        assert calls == []

    def test_python_takes_no_deps_image(self, tmp_path):
        result, calls = _wrapper(
            tmp_path, "--image", "python", "--base", "b", "--deps", "d", "--tag", "t"
        )
        assert result.returncode != 0
        assert "--deps is for --image ui only" in result.stderr
        assert calls == []

    def test_a_deps_image_for_another_platform_is_refused(self, tmp_path):
        result, calls = _wrapper(
            tmp_path,
            *("--image", "ui", "--base", "b", "--deps", "dev:arm64", "--tag", "t"),
        )
        assert result.returncode != 0
        assert "--deps is linux/arm64 but --base is linux/amd64" in result.stderr
        assert not [c for c in calls if c.startswith("buildx ")]

    def test_a_deps_image_from_another_release_is_refused(self, tmp_path):
        result, calls = _wrapper(
            tmp_path,
            *("--image", "ui", "--base", "ui:prod", "--deps", "ui:other-release"),
            *("--tag", "t"),
        )
        assert result.returncode != 0
        assert (
            "--deps and --base come from different releases: their "
            "fangorn.rebuild-stamp labels differ"
        ) in result.stderr
        assert not [c for c in calls if c.startswith("buildx ")]

    def test_one_offline_build_on_both_images(self, tmp_path):
        result, calls = _wrapper(
            tmp_path,
            *("--image", "ui", "--base", "ui:prod", "--deps", "ui:dev"),
            *("--tag", "ui:site-1"),
        )
        assert result.returncode == 0, result.stderr
        assert [
            c.split()[0] for c in calls if not c.startswith(("image ", "context "))
        ] == ["buildx"]
        assert calls[-1] == (
            "buildx build --builder desktop-linux --load --network none --progress plain "
            "--platform linux/amd64 "
            f"-f {_INFRA}/docker/ui/Dockerfile.overlay "
            "--build-arg BASE_IMAGE=ui:prod --build-arg SHIPPED_STAMP=abc123 "
            f"--build-arg DEPS_IMAGE=ui:dev -t ui:site-1 {_REPO}"
        )


class TestOneRefusalText:
    """The Python check, the UI check and the wrapper refuse in the same words."""

    def test_every_refusal_has_the_same_frame_and_stamp_line(
        self, ui_tree, ui_deps, tmp_path, capsys, monkeypatch
    ):
        monkeypatch.setattr(
            overlay_source,
            "rebuild",
            lambda tree, shipped: overlay_source.stamp_problems(tree, shipped),
        )
        assert overlay_source.main(["overlay_source.py", str(tmp_path), ""]) == 1
        python = capsys.readouterr().err
        ui = _ui_check(ui_tree, ui_deps, "").stderr
        wrapper, _ = _wrapper(
            tmp_path, "--image", "python", "--base", "b", "--tag", "t", stamp=""
        )
        assert python == wrapper.stderr
        assert ui.splitlines()[0] == python.splitlines()[0]
        assert ui.splitlines()[-1] == python.splitlines()[-1]
        assert python.splitlines()[1] in ui.splitlines()

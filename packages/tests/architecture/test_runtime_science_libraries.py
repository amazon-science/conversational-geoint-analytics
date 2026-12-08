"""The capability builder's runtimes bundle every domain science library.

MLOps trains and serves agent-written capability code against the domain
science libraries (``fangorn.roots.<domain>.science``) without naming any of
them: its deploy check allows a science library by its place in the namespace,
and the images decide what is installed. So the images are the one list, and
they must agree with the workspace: a new domain library that one image forgets
deploys code its predictor cannot import.

See ``docs/adrs/2026/q4/fangorn-namespace-packages.md``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PREDICTOR = REPO / "packages/infrastructure/docker/predictor/Dockerfile"
PYTHON = REPO / "packages/infrastructure/docker/python/Dockerfile"
_SCIENCE = re.compile(r"^fangorn\.roots\.[a-z_]+\.science\*?$")


def _members() -> dict[str, tuple[str, list[str]]]:
    """Workspace member directory → (distribution name, include patterns)."""
    root = tomllib.loads((REPO / "pyproject.toml").read_text())
    members = {}
    for member in root["tool"]["uv"]["workspace"]["members"]:
        project = tomllib.loads((REPO / member / "pyproject.toml").read_text())
        packages = project.get("tool", {}).get("setuptools", {}).get("packages", {})
        # ``packages`` is a ``find`` table or an explicit list of packages.
        include = (
            packages.get("find", {}).get("include", [])
            if isinstance(packages, dict)
            else list(packages)
        )
        members[member] = (project["project"]["name"], include)
    return members


def _science_libraries() -> dict[str, str]:
    """Directory → distribution of every workspace member that is a science library."""
    return {
        member: name
        for member, (name, include) in _members().items()
        if include and all(_SCIENCE.match(pattern) for pattern in include)
    }


def _predictor_installs() -> set[str]:
    """Workspace members the predictor image copies in to install."""
    members = set(_members())
    copied = re.findall(
        r"^COPY\s+(?:--\S+\s+)*(\S+?)/?\s+\S+$", PREDICTOR.read_text(), re.M
    )
    return {source for source in copied if source in members}


def _python_image_syncs(stage: str) -> set[str]:
    """Distributions the python image's ``stage`` syncs."""
    text = PYTHON.read_text()
    body = text.split(f"AS {stage}\n", 1)[1].split("\nFROM ", 1)[0]
    return set(re.findall(r"--package ([\w-]+)", body))


class TestTheRuntimesBundleEveryScienceLibrary:
    def test_the_workspace_has_a_science_library(self) -> None:
        assert "packages/roots/geospatial/science" in _science_libraries()

    def test_the_predictor_installs_exactly_the_science_libraries(self) -> None:
        """Every science library, and no other Fangorn package: the deploy check
        allows a compute predictor to import nothing else of ours."""
        assert _predictor_installs() == set(_science_libraries())

    def test_the_training_image_syncs_every_science_library(self) -> None:
        """Training Jobs run on the python image's prod build."""
        assert set(_science_libraries().values()) <= _python_image_syncs("builder")

    def test_the_dev_image_syncs_every_science_library(self) -> None:
        """Local training Jobs run on the dev build."""
        assert set(_science_libraries().values()) <= _python_image_syncs("dev")

    def test_no_platform_package_depends_on_a_science_library(self) -> None:
        """The builder names no domain: only a library's own domain declares it."""
        science = set(_science_libraries().values())
        for member, (name, _) in _members().items():
            if member.startswith("packages/roots/") or name in science:
                project = tomllib.loads((REPO / member / "pyproject.toml").read_text())
                domain = (
                    member.split("/")[2] if member.startswith("packages/roots/") else ""
                )
                declared = {
                    re.split(r"[\s\[<>=!~;]", dep, maxsplit=1)[0]
                    for dep in project["project"].get("dependencies", [])
                }
                foreign = {
                    dist
                    for dist in declared & science
                    if not dist.startswith(f"fangorn-roots-{domain}-")
                }
                assert not foreign, f"{member} depends on {sorted(foreign)}"

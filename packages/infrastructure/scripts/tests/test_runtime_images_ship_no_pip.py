"""No shipped Python image installs pip or keeps the pip its base brings.

Each image runs its code from a uv-built environment (a venv, or the predictor's
system site-packages that uv fills), so nothing in it runs pip. A pip that is
left in the image still carries its own vendored urllib3, msgpack and
setuptools, which the image scan reports. These checks read the Dockerfiles:
the stages each shipped target is built from, the dev targets and the fangorn-dev
image included, must uninstall the interpreter's pip, and must neither start
from a base variant that adds pip nor install it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCKER_DIR = Path(__file__).resolve().parents[2] / "docker"
SHIPPED_TARGETS = [
    ("python/Dockerfile", "prod"),
    ("python/Dockerfile", "dev"),
    ("predictor/Dockerfile", "prod"),
    ("spark/Dockerfile", "prod"),
    ("dev/Dockerfile", "dev"),
]

_FROM = re.compile(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?$", re.IGNORECASE)
_UNINSTALL_PIP = re.compile(r"^RUN\b.*\bpip uninstall\b[^&]*\spip\b")
# Spark's -python3 images are the plain ones plus apt's python3 and python3-pip.
_BASE_WITH_PIP = re.compile(r"^apache/spark:\S*-python3-")
_INSTALLS_PIP = re.compile(
    r"^RUN\b.*("
    r"\bpython3-pip\b|\bensurepip\b|\bget-pip\b"
    r"|\buv venv\b[^&;|]*\s--seed\b"
    r"|\bpip install\b[^&;|]*\spip(?![\w.-])"
    r")"
)


def _stages(dockerfile: str) -> dict[str, tuple[str, list[str]]]:
    """Stage name -> (parent image or stage, instructions)."""
    text = (DOCKER_DIR / dockerfile).read_text().replace("\\\n", " ")
    stages: dict[str, tuple[str, list[str]]] = {}
    current: list[str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _FROM.match(line)
        if match:
            current = []
            stages[match.group(2) or f"#{len(stages)}"] = (match.group(1), current)
        elif current is not None:
            current.append(line)
    return stages


def _chain(dockerfile: str, target: str) -> list[tuple[str, list[str]]]:
    """(parent, instructions) for the target stage and each stage it builds on."""
    stages = _stages(dockerfile)
    chain, name = [], target
    while name in stages:
        parent, instructions = stages[name]
        chain.append((parent, instructions))
        name = parent
    return chain


class TestShippedImagesHaveNoPip:
    @pytest.mark.parametrize(("dockerfile", "target"), SHIPPED_TARGETS)
    def test_the_target_is_a_stage(self, dockerfile: str, target: str) -> None:
        assert target in _stages(dockerfile)

    @pytest.mark.parametrize(("dockerfile", "target"), SHIPPED_TARGETS)
    def test_the_target_uninstalls_the_interpreters_pip(
        self, dockerfile: str, target: str
    ) -> None:
        assert any(
            _UNINSTALL_PIP.match(line)
            for _, instructions in _chain(dockerfile, target)
            for line in instructions
        ), f"{dockerfile}: no stage of the {target} target uninstalls pip"

    @pytest.mark.parametrize(("dockerfile", "target"), SHIPPED_TARGETS)
    def test_the_target_neither_starts_from_nor_installs_pip(
        self, dockerfile: str, target: str
    ) -> None:
        chain = _chain(dockerfile, target)
        bases = [parent for parent, _ in chain if _BASE_WITH_PIP.match(parent)]
        installs = [
            line
            for _, instructions in chain
            for line in instructions
            if _INSTALLS_PIP.match(line)
        ]
        assert not bases, f"{dockerfile}: base image adds pip: {bases}"
        assert not installs, f"{dockerfile}: a step installs pip: {installs}"

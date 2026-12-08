"""No image keeps uv's download cache.

uv caches every wheel it installs under /root/.cache/uv. A RUN that leaves the
cache in its layer ships a second copy of each package, which the image scan
reports a second time. Each uv install step must either pass --no-cache or put
the cache on a build-time cache mount, which never reaches the image.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCKER_DIR = Path(__file__).resolve().parents[2] / "docker"
DOCKERFILES = sorted(
    str(path.relative_to(DOCKER_DIR)) for path in DOCKER_DIR.glob("*/Dockerfile*")
)

_UV_INSTALL = re.compile(r"\buv (pip install|pip sync|sync)\b")


def _uv_install_steps(dockerfile: str) -> list[str]:
    text = (DOCKER_DIR / dockerfile).read_text().replace("\\\n", " ")
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith("RUN") and _UV_INSTALL.search(line)
    ]


class TestImagesKeepNoUvCache:
    def test_some_image_installs_with_uv(self) -> None:
        assert any(_uv_install_steps(dockerfile) for dockerfile in DOCKERFILES)

    @pytest.mark.parametrize("dockerfile", DOCKERFILES)
    def test_every_uv_install_leaves_no_cache_behind(self, dockerfile: str) -> None:
        cached = [
            step
            for step in _uv_install_steps(dockerfile)
            if "--no-cache" not in step and "--mount=type=cache" not in step
        ]
        assert not cached, f"{dockerfile} leaves uv's cache in the image: {cached}"

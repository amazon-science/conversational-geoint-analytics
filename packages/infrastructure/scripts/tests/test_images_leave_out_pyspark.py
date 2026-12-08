"""Only the spark image carries Spark.

pyspark is spark-iceberg's dev dependency, for running the compaction job
outside the spark image. Its wheel bundles Spark's jars, with their own netty,
Jackson and ZooKeeper, which the image scan reports. Any uv command that takes
every workspace package (``--all-packages``) would install it, so each one in
the images built on python-base and in the fangorn-dev image, and the CI
re-sync in its init.sh, must leave it out.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCKER_DIR = Path(__file__).resolve().parents[2] / "docker"
SOURCES = ["python/Dockerfile.base", "dev/Dockerfile", "dev/init.sh"]

_UV_COMMAND = re.compile(r"\buv (sync|export)\b[^&;|]*")
_LEAVES_OUT = {
    "sync": "--no-install-package pyspark",
    "export": "--no-emit-package pyspark",
}


def _all_package_commands(source: str) -> list[tuple[str, str]]:
    text = (DOCKER_DIR / source).read_text().replace("\\\n", " ")
    return [
        (match.group(1), match.group(0))
        for match in _UV_COMMAND.finditer(text)
        if "--all-packages" in match.group(0)
    ]


class TestImagesLeaveOutPyspark:
    @pytest.mark.parametrize("source", SOURCES)
    def test_the_source_installs_every_package(self, source: str) -> None:
        assert _all_package_commands(source)

    @pytest.mark.parametrize("source", SOURCES)
    def test_every_all_package_install_leaves_out_pyspark(self, source: str) -> None:
        installs = [
            command
            for verb, command in _all_package_commands(source)
            if _LEAVES_OUT[verb] not in " ".join(command.split())
        ]
        assert not installs, f"{source} installs pyspark: {installs}"

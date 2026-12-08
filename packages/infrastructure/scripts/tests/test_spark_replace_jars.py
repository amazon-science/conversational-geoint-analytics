"""The Spark image swaps distribution jars for newer releases, one for one.

replace-jars.sh takes each downloaded jar, named the way maven-jars.sh names it,
and replaces the distribution's jar with the same artifact and classifier. A
jar with no counterpart, or with several, fails the build instead of leaving
two versions of a library on the classpath. Renovate moves each swapped jar by
patch only, since a minor can break the Spark release it runs under, and the
build's image check, an unauthenticated local Spark cluster, listens on loopback
only.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "packages/infrastructure/docker/spark/replace-jars.sh"
_DOCKERFILE = _REPO / "packages/infrastructure/docker/spark/Dockerfile"


def _run_line(marker: str) -> str:
    text = _DOCKERFILE.read_text().replace("\\\n", " ")
    return next(
        line for line in text.splitlines() if line.startswith("RUN") and marker in line
    )


def _replace(tmp_path: Path, spark: list[str], updates: list[str]):
    jars, new = tmp_path / "jars", tmp_path / "updates"
    jars.mkdir()
    new.mkdir()
    for name in spark:
        (jars / name).write_text("old")
    for name in updates:
        (new / name).write_text("new")
    result = subprocess.run(  # nosec B603 B607
        ["sh", str(_SCRIPT), str(jars), str(new)], capture_output=True, text=True
    )
    return result, sorted(p.name for p in jars.iterdir())


class TestReplaceJars:
    def test_each_update_replaces_its_artifact_whatever_the_version(self, tmp_path):
        result, jars = _replace(
            tmp_path,
            [
                "netty-codec-4.2.7.Final.jar",
                "netty-codec-http-4.2.7.Final.jar",
                "lz4-java-1.8.0.jar",
                "guava-33.4.8-jre.jar",
            ],
            ["netty-codec-4.2.19.Final.jar", "lz4-java-1.12.1.jar"],
        )

        assert result.returncode == 0, result.stderr
        assert jars == [
            "guava-33.4.8-jre.jar",
            "lz4-java-1.12.1.jar",
            "netty-codec-4.2.19.Final.jar",
            "netty-codec-http-4.2.7.Final.jar",
        ]

    def test_a_classifier_replaces_only_its_own_jar(self, tmp_path):
        result, jars = _replace(
            tmp_path,
            [
                "netty-transport-native-epoll-4.2.7.Final-linux-x86_64.jar",
                "netty-transport-native-epoll-4.2.7.Final-linux-aarch_64.jar",
            ],
            ["netty-transport-native-epoll-4.2.19.Final-linux-x86_64.jar"],
        )

        assert result.returncode == 0, result.stderr
        assert jars == [
            "netty-transport-native-epoll-4.2.19.Final-linux-x86_64.jar",
            "netty-transport-native-epoll-4.2.7.Final-linux-aarch_64.jar",
        ]

    def test_an_update_without_a_counterpart_fails(self, tmp_path):
        result, jars = _replace(
            tmp_path, ["netty-codec-4.2.7.Final.jar"], ["netty-codex-4.2.19.Final.jar"]
        )

        assert result.returncode != 0
        assert jars == ["netty-codec-4.2.7.Final.jar"]

    def test_an_update_with_two_counterparts_fails(self, tmp_path):
        result, _ = _replace(
            tmp_path,
            ["zookeeper-3.9.4.jar", "zookeeper-3.9.3.jar"],
            ["zookeeper-3.9.5.jar"],
        )

        assert result.returncode != 0


class TestSparkImageBuild:
    def test_the_image_check_listens_on_loopback_only(self) -> None:
        assert "SPARK_LOCAL_IP=127.0.0.1" in _run_line("image_check.py")

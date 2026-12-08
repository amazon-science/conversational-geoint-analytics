"""The Spark and Flink images fetch their Maven jars in a cached stage of their own.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Both images used to curl their connector jars from Maven Central in the base
stage, after the weekly patch layer and the source COPY. Every rebuild missed
the layer cache there and downloaded the jars again, and Maven Central answers
the shared CI addresses with 429. The jars now come from a ``jars`` stage that
takes only their versions, which the layer cache serves until a version moves,
and ``maven-jars.sh`` checks each one against the SHA-1 Maven publishes.
"""

from __future__ import annotations

import hashlib
import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

_DOCKER = Path(__file__).resolve().parents[2] / "docker"
_FETCH = _DOCKER / "maven-jars.sh"
_IMAGES = ("spark", "flink")
_JAR = b"jar bytes"


def _stages(dockerfile: Path) -> dict[str, str]:
    """Each named stage's instructions without comments, keyed by stage name."""
    text = re.sub(r"^\s*#.*\n", "", dockerfile.read_text(), flags=re.M)
    parts = re.split(r"^FROM\s+\S+\s+AS\s+(\S+)\s*$", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _fetch(tmp_path: Path, sha1: str, coordinate: str = "org.example.lib:core:1.2.3"):
    """Run maven-jars.sh against a stub curl serving ``_JAR`` and ``sha1``."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "jar").write_bytes(_JAR)
    (tmp_path / "jar.sha1").write_text(f"{sha1}\n")
    log = tmp_path / "curl.log"
    (bindir / "curl").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'while [ "$1" != -o ]; do shift; done\n'
        "out=$2; url=$3\n"
        'case "$url" in\n'
        f'  *.sha1) cp "{tmp_path}/jar.sha1" "$out" ;;\n'
        f'  *) cp "{tmp_path}/jar" "$out" ;;\n'
        "esac\n"
    )
    (bindir / "curl").chmod(0o755)
    result = subprocess.run(  # nosec B603
        ["sh", str(_FETCH), str(tmp_path / "jars"), coordinate],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/sbin:/usr/local/bin",
            "MAVEN_REPOSITORY": "https://mirror.example/maven2",
            "MAVEN_RETRIES": "4",
        },
        timeout=60,
    )
    return result, log.read_text() if log.exists() else ""


class TestMavenJars:
    def test_a_jar_matching_its_sha1_is_kept(self, tmp_path):
        result, log = _fetch(tmp_path, hashlib.sha1(_JAR).hexdigest())  # nosec B324

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "jars/core-1.2.3.jar").read_bytes() == _JAR
        assert not (tmp_path / "jars/core-1.2.3.jar.sha1").exists()
        url = "https://mirror.example/maven2/org/example/lib/core/1.2.3/core-1.2.3.jar"
        assert f"--retry 4 -o {tmp_path}/jars/core-1.2.3.jar {url}" in log

    def test_a_classifier_names_the_jar_and_its_url(self, tmp_path):
        sha1 = hashlib.sha1(_JAR).hexdigest()  # nosec B324
        result, log = _fetch(tmp_path, sha1, "org.example.lib:core:1.2.3:linux-x86_64")

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "jars/core-1.2.3-linux-x86_64.jar").read_bytes() == _JAR
        url = (
            "https://mirror.example/maven2/org/example/lib/core/1.2.3/"
            "core-1.2.3-linux-x86_64.jar"
        )
        assert f"-o {tmp_path}/jars/core-1.2.3-linux-x86_64.jar {url}" in log

    def test_a_jar_that_does_not_match_fails_the_build(self, tmp_path):
        result, _ = _fetch(tmp_path, "0" * 40)

        assert result.returncode != 0


@pytest.mark.parametrize("image", _IMAGES)
class TestTheImagesUseTheJarsStage:
    def test_only_the_jars_stage_talks_to_maven(self, image):
        stages = _stages(_DOCKER / image / "Dockerfile")

        assert "maven-jars.sh /jars" in stages["jars"]
        for name, body in stages.items():
            if name != "jars":
                assert "curl" not in body, f"{name} downloads at build time"
        assert "COPY --from=jars /jars/" in stages["base"]

    def test_the_jars_stage_takes_nothing_that_changes_every_build(self, image):
        jars = _stages(_DOCKER / image / "Dockerfile")["jars"]

        copied = re.findall(r"^COPY\s+(?!--from)(\S+)", jars, flags=re.M)
        assert copied == ["packages/infrastructure/docker/maven-jars.sh"]
        assert "SECURITY_PATCH_EPOCH" not in jars

    def test_the_default_repository_is_not_rate_limited_maven_central(self, image):
        jars = _stages(_DOCKER / image / "Dockerfile")["jars"]

        repository = re.search(r"^ARG MAVEN_REPOSITORY=(\S+)$", jars, flags=re.M)
        assert repository, "the jars stage names no Maven repository"
        assert "repo1.maven.org" not in repository[1]

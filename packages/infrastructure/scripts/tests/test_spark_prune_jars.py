"""The Spark image removes the jars of the Spark modules its jobs never run.

prune-jars.py applies pruned-jars.txt to the distribution's jars directory: a
line deletes a jar or directory, and a ``<jar>!/<prefix>`` line deletes the
entries under the prefix from a jar that stays. A name the distribution doesn't
ship, or a prefix with no entries, fails the build, so a Spark or Hadoop release
that renames or reshades something can't put it back on the classpath unnoticed.
``${SPARK_VERSION}`` in a name is the distribution's own Spark version, read from
its spark-core jar, so a Spark bump needs no edit to the list.
"""

from __future__ import annotations

import subprocess  # nosec B404
import sys
import zipfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "packages/infrastructure/docker/spark/prune-jars.py"
_RUNTIME = "hadoop-client-runtime-3.4.2.jar"
_ENTRIES = {
    "META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\n",
    "org/apache/hadoop/fs/FileSystem.class": b"filesystem",
    "org/apache/hadoop/shaded/org/jline/reader/LineReader.class": b"jline",
    "META-INF/maven/org.jline/jline/pom.properties": b"version=3.9.0\n",
}


def _jar(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as jar:
        for name, data in entries.items():
            jar.writestr(name, data)


def _prune(
    tmp_path: Path,
    listing: str,
    shipped: tuple[str, ...] = ("derby-10.16.1.1.jar", "spark-core_2.13-4.1.3.jar"),
):
    jars = tmp_path / "jars"
    jars.mkdir()
    for name in shipped:
        (jars / name).write_text("jar")
    (jars / "connect-repl").mkdir()
    (jars / "connect-repl" / "spark-connect-client-jvm.jar").write_text("jar")
    _jar(jars / _RUNTIME, _ENTRIES)
    (jars / _RUNTIME).chmod(0o644)
    (tmp_path / "pruned.txt").write_text(listing)
    result = subprocess.run(  # nosec B603
        [sys.executable, "-I", str(_SCRIPT), str(jars), str(tmp_path / "pruned.txt")],
        capture_output=True,
        text=True,
    )
    return result, jars


class TestPruneJars:
    def test_listed_jars_and_directories_are_removed_and_the_rest_stay(self, tmp_path):
        result, jars = _prune(
            tmp_path, "# Hive\nderby-10.16.1.1.jar\n\n# Shell\nconnect-repl\n"
        )

        assert result.returncode == 0, result.stderr
        assert sorted(p.name for p in jars.iterdir()) == [
            _RUNTIME,
            "spark-core_2.13-4.1.3.jar",
        ]

    def test_a_name_the_distribution_does_not_ship_fails(self, tmp_path):
        result, jars = _prune(tmp_path, "derby-10.16.1.2.jar\n")

        assert result.returncode != 0
        assert "derby-10.16.1.2.jar" in result.stderr
        assert (jars / "derby-10.16.1.1.jar").exists()

    def test_a_prefix_removes_only_its_entries_from_a_jar_that_stays(self, tmp_path):
        result, jars = _prune(
            tmp_path,
            f"{_RUNTIME}!/org/apache/hadoop/shaded/org/jline/\n"
            f"{_RUNTIME}!/META-INF/maven/org.jline/\n",
        )

        assert result.returncode == 0, result.stderr
        with zipfile.ZipFile(jars / _RUNTIME) as jar:
            assert jar.testzip() is None
            assert {name: jar.read(name) for name in jar.namelist()} == {
                "META-INF/MANIFEST.MF": _ENTRIES["META-INF/MANIFEST.MF"],
                "org/apache/hadoop/fs/FileSystem.class": b"filesystem",
            }
        assert (jars / _RUNTIME).stat().st_mode & 0o777 == 0o644

    def test_a_prefix_with_no_entries_fails(self, tmp_path):
        result, jars = _prune(tmp_path, f"{_RUNTIME}!/org/apache/hadoop/shaded/jl/\n")

        assert result.returncode != 0
        with zipfile.ZipFile(jars / _RUNTIME) as jar:
            assert sorted(jar.namelist()) == sorted(_ENTRIES)


class TestSparkVersion:
    def test_the_version_is_the_distributions_own(self, tmp_path):
        result, jars = _prune(
            tmp_path,
            "spark-hive_2.13-${SPARK_VERSION}.jar\n",
            shipped=("spark-core_2.13-4.1.4.jar", "spark-hive_2.13-4.1.4.jar"),
        )

        assert result.returncode == 0, result.stderr
        assert not (jars / "spark-hive_2.13-4.1.4.jar").exists()
        assert (jars / "spark-core_2.13-4.1.4.jar").exists()

    def test_a_jar_of_another_spark_version_still_fails(self, tmp_path):
        result, jars = _prune(
            tmp_path,
            "spark-hive_2.13-${SPARK_VERSION}.jar\n",
            shipped=("spark-core_2.13-4.1.4.jar", "spark-hive_2.13-4.1.3.jar"),
        )

        assert result.returncode != 0
        assert "spark-hive_2.13-4.1.4.jar" in result.stderr
        assert (jars / "spark-hive_2.13-4.1.3.jar").exists()

    def test_a_distribution_without_one_spark_core_jar_fails(self, tmp_path):
        result, _ = _prune(
            tmp_path,
            "spark-hive_2.13-${SPARK_VERSION}.jar\n",
            shipped=("spark-hive_2.13-4.1.4.jar",),
        )

        assert result.returncode != 0
        assert "spark-core" in result.stderr

    def test_the_shipped_lists_name_spark_jars_by_the_placeholder(self):
        docker = _REPO / "packages/infrastructure/docker"
        for listing in [
            docker / "spark/pruned-jars.txt",
            docker / "third-party/spark-operator-controller/pruned-jars.txt",
        ]:
            pinned = [
                line
                for line in listing.read_text().splitlines()
                if line.startswith("spark-") and "${SPARK_VERSION}" not in line
            ]
            assert not pinned, (listing, pinned)

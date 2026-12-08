"""Remove what the compaction jobs never load from Spark's jars directory.

Run by the image build as ``prune-jars.py <jars-dir> <list>``. Each line of the
list names a jar or directory in ``<jars-dir>`` to delete, or, as
``<jar>!/<prefix>``, the entries under ``<prefix>`` to delete from a jar that
stays. Blank lines and lines starting with ``#`` are skipped.

A name that isn't there, or a prefix that matches no entry, fails the build. So
a Spark release that renames a jar, or a Hadoop release that stops shading a
library, stops the build instead of shipping the new copy unnoticed.

``${SPARK_VERSION}`` in a line stands for the distribution's own Spark version,
read from its single ``spark-core_<scala>-<version>.jar``. Spark's own jars carry
that version in their names, so a Spark bump needs no edit to the list, while
every other name stays exact.
"""

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

_PLACEHOLDER = "${SPARK_VERSION}"


def _strip(jar: Path, prefix: str) -> None:
    with zipfile.ZipFile(jar) as source:
        entries = source.infolist()
        kept = [entry for entry in entries if not entry.filename.startswith(prefix)]
        if len(kept) == len(entries):
            sys.exit(f"prune-jars.py: {jar.name} has no entries under {prefix}")
        with tempfile.NamedTemporaryFile(dir=jar.parent, delete=False) as stripped:
            with zipfile.ZipFile(stripped, "w") as target:
                for entry in kept:
                    target.writestr(entry, source.read(entry))
    shutil.copymode(jar, stripped.name)
    Path(stripped.name).replace(jar)


def _spark_version(jars: Path) -> str:
    cores = sorted(jars.glob("spark-core_*-*.jar"))
    if len(cores) != 1:
        found = [core.name for core in cores]
        sys.exit(f"prune-jars.py: want one spark-core jar in {jars}, found {found}")
    return cores[0].stem.split("-", 2)[2]


def main(jars: Path, listing: Path) -> None:
    """Apply every line of ``listing`` to ``jars``, failing on the first miss."""
    version = None
    for line in listing.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if _PLACEHOLDER in line:
            version = version or _spark_version(jars)
            line = line.replace(_PLACEHOLDER, version)
        name, _, prefix = line.partition("!/")
        path = jars / name
        if prefix and path.is_file():
            _strip(path, prefix)
        elif not prefix and path.is_dir():
            shutil.rmtree(path)
        elif not prefix and path.is_file():
            path.unlink()
        else:
            sys.exit(f"prune-jars.py: {name} is not in {jars}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

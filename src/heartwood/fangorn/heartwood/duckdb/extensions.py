"""The local DuckDB extension cache — the only place Fangorn loads extensions from.

The image build copies in the extensions fetched for ``DUCKDB_EXTENSION_DIR``
(``packages/infrastructure/scripts/fetch-build-inputs.sh``). Every DuckDB
connection reads that directory in place with autoinstall off, so a missing
extension fails its ``LOAD`` instead of being downloaded. To run outside the
images, populate a cache for your host with ``fetch-build-inputs.sh --platform
<os>/<arch> --out <dir>`` and export the variable (local-development.md).
"""

import os
from pathlib import Path

EXTENSION_DIR_ENV = "DUCKDB_EXTENSION_DIR"

# Every extension the pool loads; fetch-build-inputs.sh fetches exactly this set
# (asserted by packages/infrastructure/scripts/tests/test_version_lockstep.py).
DEFAULT_EXTENSIONS = ["spatial", "httpfs", "aws", "h3", "iceberg", "avro"]


def extension_directory(home_dir: str = "/tmp") -> str:  # nosec B108
    """Return the extension cache directory.

    Args:
        home_dir: DuckDB home directory, used only when ``DUCKDB_EXTENSION_DIR``
            is unset. Its ``.duckdb/extensions`` is then empty unless populated,
            so every ``LOAD`` fails rather than reaching the network.

    Returns:
        ``DUCKDB_EXTENSION_DIR`` when set, else ``<home_dir>/.duckdb/extensions``.
    """
    return os.environ.get(EXTENSION_DIR_ENV) or str(
        Path(home_dir) / ".duckdb/extensions"
    )


def extension_connect_config(home_dir: str = "/tmp") -> dict[str, str | bool]:  # nosec B108
    """Return ``duckdb.connect`` config that loads extensions only from the cache.

    Args:
        home_dir: DuckDB home directory (see :func:`extension_directory`).

    Returns:
        Config with the cache as ``extension_directory`` and autoinstall off.
    """
    return {
        "extension_directory": extension_directory(home_dir),
        "autoinstall_known_extensions": False,
    }

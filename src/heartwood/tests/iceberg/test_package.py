"""Tests for what importing the fangorn.heartwood.iceberg package requires."""

from __future__ import annotations

import subprocess
import sys

WITHOUT_PYARROW = (
    "import sys\n"
    "sys.modules['pyarrow'] = None\n"
    "from fangorn.heartwood.iceberg import IcebergCatalogConfig\n"
)


class TestPackageImport:
    def test_catalog_config_imports_without_pyarrow(self):
        # The Spark compaction image ships heartwood without pyarrow.
        result = subprocess.run(
            [sys.executable, "-c", WITHOUT_PYARROW],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

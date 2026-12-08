"""fangorn.heartwood.db imports without asyncpg, as the Spark compaction image runs it.

The Spark image installs heartwood without the ``db`` extra: its job needs only
the synchronous IAM pieces (:func:`make_token_minter`, :func:`parse_dsn_target`)
for its JDBC catalog, reached through ``fangorn.heartwood.iceberg``. The asyncpg-backed
exports (:func:`build_pool`, :func:`register_jsonb_codec`) load on first use, so
importing the package must not import asyncpg. Each check runs in a fresh
interpreter where ``import asyncpg`` fails, as it does in that image.
"""

from __future__ import annotations

import subprocess  # nosec B404
import sys
import textwrap

import pytest

_BLOCK_ASYNCPG = "import sys; sys.modules['asyncpg'] = None\n"


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        [sys.executable, "-c", _BLOCK_ASYNCPG + textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestImportWithoutAsyncpg:
    @pytest.mark.parametrize(
        "statement",
        [
            "from fangorn.heartwood.db import make_token_minter, parse_dsn_target",
            "from fangorn.heartwood.db import build_pool_kwargs",
            "from fangorn.heartwood.db import SchemaNotMigratedError, assert_tables_exist",
            "from fangorn.heartwood.iceberg import IcebergCatalogConfig",
        ],
    )
    def test_the_synchronous_api_imports(self, statement: str) -> None:
        result = _run(statement)
        assert result.returncode == 0, result.stderr

    def test_asyncpg_is_not_imported_by_the_package(self) -> None:
        result = _run(
            """
            import fangorn.heartwood.db
            assert "fangorn.heartwood.db.codecs" not in sys.modules
            assert "fangorn.heartwood.db.pool" not in sys.modules
            """
        )
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "name",
        [
            "build_pool",
            "register_jsonb_codec",
            "DEFAULT_COMMAND_TIMEOUT_S",
            "DEFAULT_CONNECT_TIMEOUT_S",
        ],
    )
    def test_an_asyncpg_export_fails_only_when_used(self, name: str) -> None:
        result = _run(f"from fangorn.heartwood.db import {name}")
        assert result.returncode != 0
        assert "asyncpg" in result.stderr


class TestTheLazyExportsResolve:
    def test_they_are_the_submodules_objects(self) -> None:
        import fangorn.heartwood.db
        from fangorn.heartwood.db import codecs, pool

        assert fangorn.heartwood.db.build_pool is pool.build_pool
        assert fangorn.heartwood.db.register_jsonb_codec is codecs.register_jsonb_codec
        assert (
            fangorn.heartwood.db.DEFAULT_COMMAND_TIMEOUT_S
            == pool.DEFAULT_COMMAND_TIMEOUT_S
        )
        assert (
            fangorn.heartwood.db.DEFAULT_CONNECT_TIMEOUT_S
            == pool.DEFAULT_CONNECT_TIMEOUT_S
        )

    def test_an_unknown_name_still_raises(self) -> None:
        import fangorn.heartwood.db

        with pytest.raises(AttributeError):
            fangorn.heartwood.db.no_such_export  # noqa: B018

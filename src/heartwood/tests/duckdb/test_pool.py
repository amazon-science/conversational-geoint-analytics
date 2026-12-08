"""Tests for the AsyncDuckDBPool.

These tests verify the DuckDB pool functionality for geospatial operations
without requiring external services (S3, etc.).
"""

import asyncio
import time
from unittest.mock import MagicMock, patch

import duckdb
import pandas as pd
import pytest

from fangorn.heartwood.duckdb import (
    DEFAULT_EXTENSIONS,
    AsyncDuckDBPool,
    DuckDBResultTypes,
)
from fangorn.heartwood.duckdb.pool import _setup_dirs


class TestExtensionCache:
    """Extensions load only from the local cache; nothing is downloaded."""

    def test_extensions_are_read_in_place_from_the_cache(self, tmp_path, monkeypatch):
        cache = tmp_path / "cache"
        cache.mkdir()
        monkeypatch.setenv("DUCKDB_EXTENSION_DIR", str(cache))

        dirs = _setup_dirs(home_dir=str(tmp_path / "home"))

        assert dirs.extensions == str(cache)
        assert not (tmp_path / "home/.duckdb/extensions").exists()

    def test_missing_extension_fails_pool_construction(self, tmp_path, monkeypatch):
        empty_cache = tmp_path / "extensions"
        empty_cache.mkdir()
        monkeypatch.setenv("DUCKDB_EXTENSION_DIR", str(empty_cache))
        close_all = AsyncDuckDBPool._close_all

        with (
            patch.object(
                AsyncDuckDBPool, "_close_all", autospec=True, side_effect=close_all
            ) as released,
            pytest.raises(RuntimeError, match="not in the local extension cache"),
        ):
            AsyncDuckDBPool(
                memory_limit_gb=1,
                pool_size=2,
                thread_limit=1,
                extensions=["spatial"],
                home_dir=str(tmp_path),
            )

        released.assert_called_once()
        pool = released.call_args.args[0]
        assert pool.executor._shutdown
        assert pool.connections == {}
        assert not any(empty_cache.rglob("*.duckdb_extension"))


class TestAsyncDuckDBPool:
    """Tests for AsyncDuckDBPool operations."""

    @pytest.fixture
    async def pool(self):
        """Create a pool instance for testing."""
        pool = AsyncDuckDBPool(
            memory_limit_gb=1,
            pool_size=1,
            thread_limit=1,
        )
        yield pool
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_pool_initialization(self, pool):
        """Test that pool initializes with correct configuration."""
        assert pool.memory_limit == 1
        assert pool.pool_size == 1
        assert pool.thread_limit == 1
        assert len(pool.connections) == 1

    @pytest.mark.asyncio
    async def test_extension_loading_spatial(self, pool):
        """Test that spatial extension is loaded and functional."""
        result = await pool.query("SELECT ST_AsText(ST_Point(-77.0, 38.9)) as point")

        assert len(result) == 1
        assert "POINT" in result["point"].iloc[0]

    @pytest.mark.asyncio
    async def test_extension_loading_h3(self, pool):
        """Test that H3 extension is loaded and functional."""
        result = await pool.query(
            "SELECT h3_latlng_to_cell_string(38.9, -77.0, 9) as cell"
        )

        assert len(result) == 1
        cell = result["cell"].iloc[0]
        assert len(cell) == 15
        assert cell.startswith("8")

    @pytest.mark.asyncio
    async def test_extension_loading_httpfs(self, pool):
        """Test that httpfs extension is loaded."""
        result = await pool.query(
            "SELECT extension_name FROM duckdb_extensions() "
            "WHERE loaded = true AND extension_name = 'httpfs'"
        )

        assert len(result) == 1
        assert result["extension_name"].iloc[0] == "httpfs"

    @pytest.mark.asyncio
    async def test_all_required_extensions_loaded(self, pool):
        """Test that all required extensions are loaded."""
        result = await pool.query(
            "SELECT extension_name FROM duckdb_extensions() WHERE loaded = true"
        )

        loaded_extensions = set(result["extension_name"].tolist())

        for ext in DEFAULT_EXTENSIONS:
            assert ext in loaded_extensions, f"Extension {ext} not loaded"

    @pytest.mark.asyncio
    async def test_query_execution_simple(self, pool):
        """Test basic query execution."""
        result = await pool.query("SELECT 1 as value, 'test' as name")

        assert len(result) == 1
        assert result["value"].iloc[0] == 1
        assert result["name"].iloc[0] == "test"

    @pytest.mark.asyncio
    async def test_query_execution_with_params(self, pool):
        """Test query execution with parameter substitution."""
        result = await pool.query(
            "SELECT $value as value, $name as name",
            params={"value": 42, "name": "test_param"},
        )

        assert len(result) == 1
        assert result["value"].iloc[0] == 42
        assert result["name"].iloc[0] == "test_param"

    @pytest.mark.asyncio
    async def test_memory_limit_configuration(self, pool):
        """Test that memory limit is configured correctly."""
        result = await pool.query(
            "SELECT current_setting('memory_limit') as memory_limit"
        )

        assert len(result) == 1
        memory_limit = result["memory_limit"].iloc[0]
        # DuckDB may report in GB, GiB, or MiB format
        assert "953" in memory_limit or "1" in memory_limit

    @pytest.mark.asyncio
    async def test_connection_reuse(self, pool):
        """Test that connections are properly reused from the pool."""
        for i in range(3):
            result = await pool.query(f"SELECT {i} as value")
            assert result["value"].iloc[0] == i

        assert len(pool.connections) == 1

    @pytest.mark.asyncio
    async def test_spatial_query_with_geometry(self, pool):
        """Test spatial query creating and manipulating geometry."""
        result = await pool.query("""
            SELECT
                ST_AsText(ST_Buffer(ST_Point(-77.0, 38.9), 0.01)) as buffered,
                ST_Area(ST_Buffer(ST_Point(-77.0, 38.9), 0.01)) as area
        """)

        assert len(result) == 1
        assert "POLYGON" in result["buffered"].iloc[0]
        assert result["area"].iloc[0] > 0

    @pytest.mark.asyncio
    async def test_h3_cell_to_boundary(self, pool):
        """Test H3 cell to boundary conversion."""
        result = await pool.query("""
            SELECT h3_cell_to_boundary_wkt(
                h3_latlng_to_cell_string(38.9, -77.0, 9)
            ) as boundary
        """)

        assert len(result) == 1
        boundary = result["boundary"].iloc[0]
        assert "POLYGON" in boundary

    @pytest.mark.asyncio
    async def test_query_arrow_result_type_returns_table(self, pool):
        """Arrow result type returns a pyarrow.Table, not a RecordBatchReader."""
        import pyarrow as pa

        result = await pool.query(
            "SELECT 1 as value, 'hello' as name",
            result_type=DuckDBResultTypes.ARROW,
        )

        assert isinstance(result, pa.Table)
        assert result.num_rows == 1
        assert result.column_names == ["value", "name"]

    @pytest.mark.asyncio
    async def test_query_arrow_multi_row(self, pool):
        """Arrow result handles multi-row results correctly."""
        import pyarrow as pa

        result = await pool.query(
            "SELECT * FROM (VALUES (1, 'a'), (2, 'b'), (3, 'c')) AS t(id, letter)",
            result_type=DuckDBResultTypes.ARROW,
        )

        assert isinstance(result, pa.Table)
        assert result.num_rows == 3
        assert result.column("id").to_pylist() == [1, 2, 3]


# Mock data for concurrency tests
MOCK_DATA = pd.DataFrame({"col_a": [1, 2, 3], "col_b": [4, 5, 6]})


def _long_running_query(seconds: int) -> pd.DataFrame:
    """Simulate a long-running query."""
    time.sleep(seconds)
    return MOCK_DATA


class TestAsyncDuckDBPoolConcurrency:
    """Tests for AsyncDuckDBPool concurrency and timeout behavior."""

    @pytest.fixture
    def mock_connection(self):
        """Create a mock DuckDB connection."""
        conn = MagicMock(spec=duckdb.DuckDBPyConnection)
        conn.execute.return_value.df.return_value = MOCK_DATA
        return conn

    @pytest.fixture
    async def mocked_pool(self, mock_connection) -> AsyncDuckDBPool:
        """Create a pool with mocked connections for concurrency testing."""
        with patch("duckdb.connect", return_value=mock_connection):
            pool = AsyncDuckDBPool(
                pool_size=4,
                query_timeout=10,
                queue_wait_time=120,
            )
            yield pool
            await pool.shutdown()

    @pytest.mark.asyncio
    async def test_concurrent_queries(self, mocked_pool):
        """Test that multiple queries can run concurrently."""
        queries = [mocked_pool.query("SELECT * FROM test") for _ in range(3)]
        results = await asyncio.gather(*queries)
        assert all(isinstance(r, pd.DataFrame) for r in results)

    @pytest.mark.asyncio
    async def test_concurrent_many_queries(self, mocked_pool):
        """Test pool handles many concurrent queries."""
        queries = [mocked_pool.query("SELECT * FROM test") for _ in range(300)]
        results = await asyncio.gather(*queries)
        assert all(isinstance(r, pd.DataFrame) for r in results)

    @pytest.mark.asyncio
    async def test_queue_wait_timeout(self, mocked_pool, mock_connection):
        """Test that queries timeout when waiting too long for a connection."""
        mocked_pool.queue_wait_time = 1
        mock_connection.execute.return_value.df.side_effect = lambda: (
            _long_running_query(5)
        )
        queries = [mocked_pool.query("SELECT * FROM test") for _ in range(10)]
        results = await asyncio.gather(*queries, return_exceptions=True)
        # 4 queries run at once, so the other 6 should timeout
        assert len([r for r in results if isinstance(r, TimeoutError)]) == 6

    @pytest.mark.asyncio
    async def test_query_timeout(self, mocked_pool, mock_connection):
        """Test that individual queries timeout."""
        mocked_pool.query_timeout = 1
        mock_connection.execute.return_value.df.side_effect = lambda: (
            _long_running_query(10)
        )
        with pytest.raises(TimeoutError):
            await mocked_pool.query("SELECT * FROM test")

    @pytest.mark.asyncio
    async def test_pool_shutdown(self, mocked_pool):
        """Test that pool shuts down cleanly."""
        await mocked_pool.shutdown()
        assert mocked_pool.pool.empty()
        assert len(mocked_pool.connections) == 0


class TestS3CredentialChain:
    """Tests for S3 credential chain configuration."""

    @pytest.mark.asyncio
    async def test_setup_s3_calls_credential_chain(self):
        """Test that _setup_s3 attempts credential_chain (graceful failure without creds)."""
        pool = AsyncDuckDBPool(pool_size=1)
        # Pool initializes without error even if credentials are unavailable
        assert len(pool.connections) == 1
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_with_custom_endpoint_includes_endpoint(self):
        """HTTP custom endpoints remain plaintext for local MinIO."""
        from unittest.mock import MagicMock

        pool = AsyncDuckDBPool(pool_size=1, s3_endpoint="http://minio:9000")

        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_called = mock_conn.sql.call_args[0][0]
        assert "credential_chain" in sql_called
        assert "minio:9000" in sql_called
        assert "USE_SSL false" in sql_called
        assert "VERIFY_SSL true" in sql_called
        assert "URL_STYLE 'path'" in sql_called
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_https_endpoint_enables_ssl(self):
        """HTTPS custom endpoints enable TLS in the credential-chain secret."""
        pool = AsyncDuckDBPool(
            pool_size=1,
            s3_endpoint="https://s3.customer.internal:443",
        )

        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_called = mock_conn.sql.call_args[0][0]
        assert "s3.customer.internal:443" in sql_called
        assert "USE_SSL true" in sql_called
        assert "VERIFY_SSL true" in sql_called
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_ssl_override_supports_bare_endpoint(self):
        """Explicit TLS setting supports endpoints supplied without a scheme."""
        pool = AsyncDuckDBPool(
            pool_size=1,
            s3_endpoint="s3.customer.internal:443",
            s3_use_ssl=True,
        )

        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_called = mock_conn.sql.call_args[0][0]
        assert "USE_SSL true" in sql_called
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_ssl_override_beats_https_scheme(self):
        """An explicit false setting overrides HTTPS scheme inference."""
        pool = AsyncDuckDBPool(
            pool_size=1,
            s3_endpoint="https://s3.customer.internal:443",
            s3_use_ssl=False,
        )

        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_called = mock_conn.sql.call_args[0][0]
        assert "ENDPOINT 's3.customer.internal:443'" in sql_called
        assert "USE_SSL false" in sql_called
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_configures_custom_ca_cert_file(self):
        """The mounted customer CA is passed to DuckDB's TLS setting."""
        pool = AsyncDuckDBPool(
            pool_size=1,
            s3_endpoint="https://s3.customer.internal:443",
            s3_ca_cert_file="/etc/ssl/certs/customer-ca.pem",
        )

        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_calls = [call.args[0] for call in mock_conn.sql.call_args_list]
        assert sql_calls[0] == ("SET ca_cert_file='/etc/ssl/certs/customer-ca.pem'")
        assert "VERIFY_SSL true" in sql_calls[1]
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_quotes_operator_controlled_values(self):
        """Endpoint, region, and CA values cannot inject secret options."""
        pool = AsyncDuckDBPool(
            pool_size=1,
            s3_region="region'with-quote",
            s3_endpoint="https://host'with-quote",
            s3_ca_cert_file="/certs/customer's-ca.pem",
        )

        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_calls = [call.args[0] for call in mock_conn.sql.call_args_list]
        assert sql_calls[0] == "SET ca_cert_file='/certs/customer''s-ca.pem'"
        assert "REGION 'region''with-quote'" in sql_calls[1]
        assert "ENDPOINT 'host''with-quote'" in sql_calls[1]
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_setup_s3_with_region(self):
        """Test that region is included in the credential_chain SQL."""
        from unittest.mock import MagicMock

        pool = AsyncDuckDBPool(pool_size=1, s3_region="eu-west-1")
        mock_conn = MagicMock()
        pool._setup_s3(mock_conn)
        sql_called = mock_conn.sql.call_args[0][0]
        assert "REGION 'eu-west-1'" in sql_called
        await pool.shutdown()

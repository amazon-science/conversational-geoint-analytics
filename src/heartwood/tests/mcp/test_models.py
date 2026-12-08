"""Tests for heartwood MCP models."""

from fangorn.heartwood.enums.content_labels import ContentLabels
from fangorn.heartwood.mcp.models import MCPServerSettings


class TestMCPServerSettings:
    def test_default_values(self):
        config = MCPServerSettings()
        assert config.server_name == "mcp-server"
        assert config.host == "127.0.0.1"
        assert config.port == 8000
        assert config.transport == "streamable-http"
        assert config.instructions is None

    def test_custom_values(self):
        config = MCPServerSettings(
            server_name="roots-geospatial-esri",
            host="0.0.0.0",
            port=8001,
            transport="streamable-http",
            instructions="ESRI server",
        )
        assert config.server_name == "roots-geospatial-esri"
        assert config.port == 8001
        assert config.transport == "streamable-http"
        assert config.instructions == "ESRI server"

    def test_keep_alive_exceeds_gateway_idle_timeout(self):
        """uvicorn keep-alive MUST outlast the gateway's upstream idle timeout.

        The Envoy Gateway BackendTrafficPolicy for the roots MCP routes sets
        ``connectionIdleTimeout: 120s``. Envoy pools and reuses upstream
        connections; if uvicorn's keep-alive is shorter, uvicorn reaps an idle
        connection Envoy still believes is live, Envoy dispatches onto it, and
        the upstream RSTs before responding -> intermittent ``503 UC``
        (upstream_reset_before_response_started). The default must stay above
        that 120s bound (and well above uvicorn's own 5s default, which is what
        caused the flake). If the gateway policy changes, change this together.
        """
        _ROOTS_GATEWAY_IDLE_TIMEOUT_S = 120
        assert MCPServerSettings().timeout_keep_alive > _ROOTS_GATEWAY_IDLE_TIMEOUT_S

    def test_iceberg_iam_auth_defaults_off_and_reaches_the_catalog_config(
        self, monkeypatch
    ):
        """The chart sets ROOTS_<TYPE>_ICEBERG_IAM_AUTH beside the passwordless
        URI; a dropped pass-through would leave every Roots server on password
        auth against a proxy that has none."""
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        base = dict(
            iceberg_catalog_uri="postgresql://xylem_user@proxy:5432/fangorn",
            iceberg_warehouse="s3://bucket/xylem/iceberg",
        )
        assert MCPServerSettings(**base).iceberg_iam_auth is False
        assert MCPServerSettings(**base).iceberg_config().iam_auth is False
        assert (
            MCPServerSettings(**base, iceberg_iam_auth=True).iceberg_config().iam_auth
        )


class TestContentLabels:
    def test_dataset_value(self):
        assert ContentLabels.DATASET.value == "dataset"

    def test_status_value(self):
        assert ContentLabels.STATUS.value == "status"

    def test_error_value(self):
        assert ContentLabels.ERROR.value == "error"

    def test_is_str_enum(self):
        assert ContentLabels.DATASET == "dataset"

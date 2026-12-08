"""Tests for the roots-mlops-capabilities configuration."""

import os
from unittest.mock import patch

import pytest

_REQUIRED_ENV = {
    "ROOTS_CAPABILITIES_POSTGRES_DSN": "postgresql://u@h/db",
    "ROOTS_CAPABILITIES_WARDEN_URL": "http://warden:8010",
}


class TestCapabilitiesConfig:
    def test_defaults_with_required_env_vars(self):
        with patch.dict(os.environ, _REQUIRED_ENV, clear=False):
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            cfg = CapabilitiesConfig()
            assert cfg.server_name == "roots-mlops-capabilities"
            assert cfg.kserve_namespace == "fangorn-mlops"
            assert cfg.xylem_url.startswith("http://fangorn-xylem")
            assert cfg.postgres_dsn.get_secret_value() == "postgresql://u@h/db"
            assert cfg.warden_url == "http://warden:8010"
            assert 1.0 <= cfg.predict_timeout <= 600.0
            # IAM DB auth is opt-in per environment; dev/prod stay password-based.
            assert cfg.db_iam_auth is False
            assert cfg.db_region is None

    def test_the_shared_name_limit_is_this_servers_tool_name_budget(self):
        """Entmoot refuses a build past the same limit, so it must be the one
        the gateway applies to names listed under this server."""
        with patch.dict(os.environ, _REQUIRED_ENV, clear=False):
            from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH
            from fangorn.roots.geospatial.common.tool_names import tool_name_budget
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            cfg = CapabilitiesConfig()

        assert tool_name_budget(cfg.server_name) == MAX_CAPABILITY_NAME_LENGTH

    def test_missing_postgres_dsn_errors(self):
        with patch.dict(
            os.environ,
            {"ROOTS_CAPABILITIES_WARDEN_URL": "http://warden:8010"},
            clear=True,
        ):
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            with pytest.raises(ValueError):
                CapabilitiesConfig()

    def test_predict_timeout_bounds_enforced(self):
        with patch.dict(
            os.environ,
            {**_REQUIRED_ENV, "ROOTS_CAPABILITIES_PREDICT_TIMEOUT": "0.5"},
            clear=False,
        ):
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            with pytest.raises(ValueError):
                CapabilitiesConfig()

    def test_xylem_refresh_deadline_bounds_enforced(self):
        with patch.dict(
            os.environ,
            {
                **_REQUIRED_ENV,
                "ROOTS_CAPABILITIES_XYLEM_REFRESH_DEADLINE_SECONDS": "120",
            },
            clear=False,
        ):
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            with pytest.raises(ValueError):
                CapabilitiesConfig()

    def test_smoke_plus_refresh_deadline_under_tool_call_budget(self):
        """The register-time smoke poll and the gateway-refresh publish run in
        the same handler, so their default budgets must sum to less than the
        Entmoot per-tool-call budget — otherwise a cold first registration
        against a stalled Xylem is cancelled before the ``discoverable: false``
        warning reaches the agent. Pins the relationship the field descriptions
        state in prose. An operator can still override either field into a
        budget-violating sum; that margin is the convention they own.
        """
        with patch.dict(os.environ, _REQUIRED_ENV, clear=False):
            from fangorn.heartwood.config.timeouts import TIMEOUTS
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            cfg = CapabilitiesConfig()
            assert (
                cfg.smoke_ready_timeout + cfg.xylem_refresh_deadline_seconds
                < TIMEOUTS.agent_tool_call
            )

    @pytest.mark.asyncio
    async def test_client_wiring_threads_config_knobs(self):
        """build_xylem_refresh_client must thread all three retry knobs. The
        client's own defaults equal the config defaults, so a dropped or
        mis-named kwarg would leave every test green while silently ignoring an
        operator's tuning — this pins the wiring with non-default values.
        """
        env = {
            **_REQUIRED_ENV,
            "ROOTS_CAPABILITIES_XYLEM_REFRESH_MAX_ATTEMPTS": "7",
            "ROOTS_CAPABILITIES_XYLEM_REFRESH_BACKOFF_SECONDS": "2.5",
            "ROOTS_CAPABILITIES_XYLEM_REFRESH_DEADLINE_SECONDS": "40",
        }
        with patch.dict(os.environ, env, clear=False):
            from fangorn.roots.mlops.capabilities.app import build_xylem_refresh_client
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            client = build_xylem_refresh_client(CapabilitiesConfig())
            try:
                assert client._max_attempts == 7
                assert client._backoff_seconds == 2.5
                assert client._deadline_seconds == 40.0
            finally:
                await client.close()

    def test_reaper_wiring_threads_config_knobs(self):
        """The chart sets both ages from mlops.reaper; a dropped kwarg would leave
        the reaper on its own defaults."""
        from datetime import timedelta
        from unittest.mock import MagicMock

        env = {
            **_REQUIRED_ENV,
            "ROOTS_CAPABILITIES_REAPER_INTERVAL_SECONDS": "60",
            "ROOTS_CAPABILITIES_REAPER_UNHEALTHY_AFTER_MINUTES": "5",
            "ROOTS_CAPABILITIES_REAPER_UNUSED_AFTER_HOURS": "48",
            "ROOTS_CAPABILITIES_PUBLISH_DRAIN_SECONDS": "120",
        }
        with patch.dict(os.environ, env, clear=False):
            from fangorn.roots.mlops.capabilities.app import build_endpoint_reaper
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            reaper = build_endpoint_reaper(
                CapabilitiesConfig(), MagicMock(), MagicMock()
            )

        assert reaper._interval_s == 60.0
        assert reaper._unhealthy_after == timedelta(minutes=5)
        assert reaper._unused_after == timedelta(hours=48)
        assert reaper._drain == timedelta(seconds=120)

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("ROOTS_CAPABILITIES_EVALUATION_BATCH_SIZE", "0"),
            ("ROOTS_CAPABILITIES_EVALUATION_BATCH_SIZE", "1001"),
            ("ROOTS_CAPABILITIES_EVALUATION_MAX_ROWS", "0"),
            ("ROOTS_CAPABILITIES_EVALUATION_MAX_ROWS", "100001"),
        ],
    )
    def test_evaluation_bounds_are_enforced(self, name: str, value: str) -> None:
        with patch.dict(os.environ, {**_REQUIRED_ENV, name: value}, clear=False):
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            with pytest.raises(ValueError):
                CapabilitiesConfig()

    def test_evaluation_batch_defaults_are_safe(self) -> None:
        with patch.dict(os.environ, _REQUIRED_ENV, clear=False):
            from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig

            config = CapabilitiesConfig()

        assert (config.evaluation_batch_size, config.evaluation_max_rows) == (
            128,
            10_000,
        )

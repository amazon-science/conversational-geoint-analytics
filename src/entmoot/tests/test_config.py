"""Tests for entmoot configuration."""

from unittest.mock import patch

import pytest
from pydantic import ValidationError

from fangorn.entmoot.api.main import main
from fangorn.entmoot.config import EntmootConfig


class TestTheServerBind:
    def test_entmoot_server_binds_loopback_by_default(self, monkeypatch):
        monkeypatch.delenv("ENTMOOT_HOST", raising=False)
        with patch("fangorn.entmoot.api.main.uvicorn.run") as run:
            main()
        assert run.call_args.kwargs["host"] == "127.0.0.1"

    def test_entmoot_host_sets_the_bind(self, monkeypatch):
        monkeypatch.setenv("ENTMOOT_HOST", "192.0.2.10")
        with patch("fangorn.entmoot.api.main.uvicorn.run") as run:
            main()
        assert run.call_args.kwargs["host"] == "192.0.2.10"


class TestEntmootConfig:
    def test_default_values(self):
        config = EntmootConfig()
        assert config.host == "127.0.0.1"
        assert config.port == 8020
        assert config.debug is False

    def test_default_urls(self):
        config = EntmootConfig()
        assert config.xylem_url == "http://localhost:8000"
        assert config.warden_url == "http://localhost:8010"

    def test_aws_region_is_required(self, monkeypatch):
        # Region has no default and no None: with none provided anywhere,
        # constructing the config fails loudly rather than guessing a region.
        for var in ("ENTMOOT_AWS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError):
            EntmootConfig()

    def test_aws_region_reads_ambient_aws_region(self, monkeypatch):
        # The single source: the ambient AWS_REGION a pod already carries.
        for var in ("ENTMOOT_AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        assert EntmootConfig().aws_region == "eu-west-1"

    def test_empty_aws_region_is_rejected(self, monkeypatch):
        # min_length=1 rejects it: a present-but-empty env var is still a
        # provided value, so it cannot satisfy the required region nor reach
        # boto as region_name="".
        for var in ("ENTMOOT_AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("AWS_REGION", "")
        with pytest.raises(ValidationError):
            EntmootConfig()

    def test_default_bedrock_config(self):
        config = EntmootConfig(aws_region="us-east-1")
        assert config.bedrock_max_retries == 3
        assert config.bedrock_read_timeout == 600
        assert config.bedrock_connect_timeout == 30

    def test_default_pool_config(self):
        config = EntmootConfig()
        assert config.pool_max_connections == 100
        assert config.pool_max_keepalive == 20
        assert config.pool_timeout == 30.0

    def test_db_iam_auth_defaults_off(self):
        """IAM DB auth is opt-in per environment; dev/prod must stay password-based."""
        config = EntmootConfig()
        assert config.db_iam_auth is False
        assert config.db_region is None

    def test_port_validation(self):
        with pytest.raises(Exception):
            EntmootConfig(port=0)

    def test_port_max_validation(self):
        with pytest.raises(Exception):
            EntmootConfig(port=70000)

    def test_custom_values(self):
        config = EntmootConfig(
            host="127.0.0.1",
            port=9000,
            debug=True,
        )
        assert config.host == "127.0.0.1"
        assert config.port == 9000
        assert config.debug is True


class TestTimeoutInvariants:
    """Runtime validation of cross-timeout invariants.

    Timeouts across the stack must nest inner < outer so a failure surfaces as
    a structured error at the right layer instead of a raw cancellation/silent
    truncation (the rule TimeoutTiers documents). These are the config-level
    guards; the worker adds startup validators for the lease/autoclaim pair.
    """

    def test_shipped_defaults_are_valid(self):
        """The committed defaults must satisfy every invariant — beyond the
        required region, no env override should be needed to construct a valid
        config."""
        c = EntmootConfig(aws_region="us-east-1")  # must not raise
        assert c.execution_timeout < c.worker_job_timeout
        assert c.chat_effect_tool_timeout <= c.chat_sandbox_timeout_ms / 1000

    def test_execution_timeout_must_be_below_job_timeout(self):
        with pytest.raises(ValueError, match="execution_timeout"):
            EntmootConfig(execution_timeout=600.0, worker_job_timeout=600.0)

    def test_effect_tool_timeout_must_fit_sandbox_step(self):
        """A slow SDK tool call (CreateArtifact) runs inside one execute_python
        step; its per-call budget must not exceed the step's sandbox budget or
        the sandbox silently truncates it before a structured timeout fires."""
        with pytest.raises(ValueError, match="chat_effect_tool_timeout"):
            EntmootConfig(
                chat_effect_tool_timeout=300.0,
                chat_sandbox_timeout_ms=120_000,  # 120s < 300s → inverted
            )

    def test_effect_tool_timeout_equal_to_sandbox_is_allowed(self):
        """Boundary: equal budgets are valid (<=), only strictly-greater fails."""
        c = EntmootConfig(
            chat_effect_tool_timeout=120.0,
            chat_sandbox_timeout_ms=120_000,
        )
        assert c.chat_effect_tool_timeout == 120.0


class TestDbPoolSizing:
    """One pool per process: a single min/max replaces the per-store sizes."""

    def test_defaults_keep_the_former_floor_and_largest_cap(self):
        config = EntmootConfig(aws_region="us-east-1")
        assert config.db_pool_min_size == 2
        assert config.db_pool_size == 10

    def test_sizes_read_from_env(self, monkeypatch):
        monkeypatch.setenv("ENTMOOT_DB_POOL_SIZE", "20")
        monkeypatch.setenv("ENTMOOT_DB_POOL_MIN_SIZE", "4")
        config = EntmootConfig(aws_region="us-east-1")
        assert (config.db_pool_min_size, config.db_pool_size) == (4, 20)

    def test_min_above_max_is_rejected(self):
        with pytest.raises(ValidationError, match="db_pool_min_size"):
            EntmootConfig(aws_region="us-east-1", db_pool_size=4, db_pool_min_size=5)

    def test_worker_pool_derives_from_concurrency_by_default(self):
        config = EntmootConfig(aws_region="us-east-1")
        assert config.worker_concurrency == 8
        assert config.db_worker_pool_size is None
        # 8 jobs × 2 connections + 2 for the autoclaim/lease background tasks.
        assert config.worker_db_pool_size == 18

    def test_worker_pool_grows_with_concurrency(self):
        config = EntmootConfig(aws_region="us-east-1", worker_concurrency=20)
        assert config.worker_db_pool_size == 42

    def test_explicit_worker_pool_size_is_honoured(self):
        config = EntmootConfig(aws_region="us-east-1", db_worker_pool_size=30)
        assert config.worker_db_pool_size == 30

    def test_worker_pool_size_reads_from_env(self, monkeypatch):
        monkeypatch.setenv("ENTMOOT_DB_WORKER_POOL_SIZE", "25")
        assert EntmootConfig(aws_region="us-east-1").worker_db_pool_size == 25

    def test_worker_pool_below_concurrency_is_rejected(self):
        """Fewer connections than jobs would queue jobs on pool.acquire()."""
        with pytest.raises(ValidationError, match="below worker_concurrency"):
            EntmootConfig(
                aws_region="us-east-1", worker_concurrency=8, db_worker_pool_size=5
            )

    def test_worker_pool_at_concurrency_plus_headroom_is_accepted(self):
        config = EntmootConfig(
            aws_region="us-east-1", worker_concurrency=8, db_worker_pool_size=10
        )
        assert config.worker_db_pool_size == 10

    def test_min_above_worker_pool_is_rejected(self):
        with pytest.raises(ValidationError, match="db_pool_min_size"):
            EntmootConfig(
                aws_region="us-east-1",
                worker_concurrency=1,
                db_worker_pool_size=3,
                db_pool_min_size=4,
                db_pool_size=10,
            )

    def test_retired_per_store_sizes_are_gone(self):
        stores = ("agent", "chat", "script", "alert", "offload")
        retired = {f"db_{name}_pool_size" for name in stores} | {
            "db_llm_settings_pool_size",
            "db_model_catalog_pool_size",
        }
        assert not retired & set(EntmootConfig.model_fields)


class TestOpenAIModelIdsParsing:
    """``openai_model_ids`` accepts a YAML list (helm values) or a
    comma-separated env string (``ENTMOOT_OPENAI_MODEL_IDS``), normalising both
    to a stripped, empty-free list."""

    def test_comma_separated_string_is_split(self):
        config = EntmootConfig(aws_region="us-east-1", openai_model_ids="a,b,c")
        assert config.openai_model_ids == ["a", "b", "c"]

    def test_whitespace_around_items_is_stripped(self):
        config = EntmootConfig(aws_region="us-east-1", openai_model_ids=" a , b ")
        assert config.openai_model_ids == ["a", "b"]

    def test_empty_items_are_dropped(self):
        config = EntmootConfig(aws_region="us-east-1", openai_model_ids="a,,b,")
        assert config.openai_model_ids == ["a", "b"]

    def test_empty_string_is_an_empty_list(self):
        config = EntmootConfig(aws_region="us-east-1", openai_model_ids="")
        assert config.openai_model_ids == []

    def test_a_list_passes_through_stripped(self):
        config = EntmootConfig(
            aws_region="us-east-1", openai_model_ids=[" a ", "b", ""]
        )
        assert config.openai_model_ids == ["a", "b"]

    def test_default_is_an_empty_list(self):
        config = EntmootConfig(aws_region="us-east-1")
        assert config.openai_model_ids == []

    def test_a_non_sequence_is_rejected(self):
        with pytest.raises(TypeError, match="comma-separated string or a list"):
            EntmootConfig(aws_region="us-east-1", openai_model_ids=42)

    def test_env_string_is_split(self, monkeypatch):
        monkeypatch.setenv("ENTMOOT_OPENAI_MODEL_IDS", "llama3.2-3b, qwen2.5-3b")
        config = EntmootConfig(aws_region="us-east-1")
        assert config.openai_model_ids == ["llama3.2-3b", "qwen2.5-3b"]


class TestMapSnapshotTimings:
    """grace < wait < ttl, the wait inside one step, the browser below grace."""

    def test_defaults_nest(self):
        config = EntmootConfig()
        assert config.map_snapshot_wait_s == 10.0
        assert config.map_snapshot_error_grace_s == 6.0

    @pytest.mark.parametrize(
        "overrides",
        [
            {"map_snapshot_error_grace_s": 10.0},  # grace == wait
            {"map_snapshot_wait_s": 5.0},  # wait < grace
            {"map_snapshot_wait_s": 30.0, "map_snapshot_ttl_s": 20},  # ttl < wait
            {"chat_sandbox_timeout_ms": 8_000},  # wait outlasts the step
        ],
    )
    def test_timings_that_do_not_nest_fail_at_startup(self, overrides):
        with pytest.raises(ValidationError, match="Map snapshot timings must nest"):
            EntmootConfig(**overrides)

    def test_browser_settle_wait_is_below_the_error_grace(self):
        # The browser's settle timeout lives in TypeScript; an error reply from
        # a mapless tab is held for the grace so the tab with the map can post.
        import re
        from pathlib import Path

        ts = (
            Path(__file__).resolve().parents[3]
            / "packages/ui/app/lib/map/map-snapshot.ts"
        ).read_text()
        match = re.search(r"SNAPSHOT_SETTLE_TIMEOUT_MS = (\d+);", ts)
        assert match, "SNAPSHOT_SETTLE_TIMEOUT_MS not found in map-snapshot.ts"
        settle_s = int(match.group(1)) / 1000
        assert settle_s < EntmootConfig().map_snapshot_error_grace_s


class TestMapStateWait:
    def test_default(self):
        assert EntmootConfig().map_state_wait_s == 10.0

    def test_wait_outlasting_the_step_fails_at_startup(self):
        with pytest.raises(ValidationError, match="map_state_wait_s"):
            EntmootConfig(map_state_wait_s=20.0, chat_sandbox_timeout_ms=15_000)

    def test_bridge_timeout_covers_any_configurable_wait(self):
        from fangorn.entmoot.domain.local_tool_suites import (
            MAP_STATE_INVOKE_TIMEOUT,
            MAP_STATE_WAIT_CEILING_S,
        )

        ceiling = EntmootConfig.model_fields["map_state_wait_s"].metadata
        assert any(getattr(m, "le", None) == MAP_STATE_WAIT_CEILING_S for m in ceiling)
        assert MAP_STATE_INVOKE_TIMEOUT > MAP_STATE_WAIT_CEILING_S

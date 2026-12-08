"""Tests for request-supplied dataset-location validation.

A model-backed compute capability takes a dataset reference and reads it
*inside the predictor pod*, which holds workspace AWS credentials. An
unvalidated ``location`` in the request body is therefore a read primitive for
everything those credentials reach, so it is checked here before the invoke
ever leaves this process. The predictor harness re-checks independently — the
endpoint is also reachable in-cluster without passing through this server — so
these tests cover the first of two gates, not the only one.
"""

from unittest.mock import MagicMock, patch

import pytest

from fangorn.roots.mlops.capabilities._dynamic import (
    validate_dataset_refs,
    workspace_data_prefix,
)

BUCKET = "fangorn-test"
# The prefix DATASETS live under — what the boundary must be computed from.
DATA_PREFIX = "xylem"
# This server's own output prefix, deliberately DIFFERENT. The gate read this
# by mistake, which made it reject every real handle in every deployed
# environment (the chart sets ROOTS_CAPABILITIES_S3_PREFIX=roots-mlops-capabilities
# while datasets live under xylem). Keeping the two distinct here is what makes
# a regression back to s3_prefix fail these tests instead of passing them.
OUTPUT_PREFIX = "roots-mlops-capabilities"


@pytest.fixture(autouse=True)
def _config(monkeypatch):
    """Point the prefix builder at a known bucket/prefix pair.

    The env vars are required because ``fangorn.roots.mlops.capabilities.app`` builds its
    config at import time, and patching its ``config`` attribute imports it.
    """
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")
    config = MagicMock(
        s3_bucket=BUCKET, s3_prefix=OUTPUT_PREFIX, data_prefix=DATA_PREFIX
    )
    with patch("fangorn.roots.mlops.capabilities.app.config", config):
        yield config


def _in_workspace(workspace_id: str = "ws-A") -> str:
    return f"s3://{BUCKET}/{DATA_PREFIX}/{workspace_id}/query/abc.parquet"


class TestWorkspaceDataPrefix:
    def test_mirrors_the_dataset_key_layout(self):
        assert workspace_data_prefix("ws-A") == f"s3://{BUCKET}/{DATA_PREFIX}/ws-A"

    def test_uses_the_data_prefix_not_the_servers_own_output_prefix(self):
        """The regression guard for the deployed-environment breakage.

        ``s3_prefix`` is per-server and names no dataset location; reading it
        made the gate reject every legitimate handle. Assert the resolved value
        contains the data prefix and NOT the output prefix.
        """
        resolved = workspace_data_prefix("ws-A")
        assert f"/{DATA_PREFIX}/" in resolved
        assert OUTPUT_PREFIX not in resolved

    def test_returns_none_without_a_configured_bucket(self):
        """No bucket → the boundary is unknown, not absent. Callers fail closed."""
        with patch(
            "fangorn.roots.mlops.capabilities.app.config", MagicMock(s3_bucket="")
        ):
            assert workspace_data_prefix("ws-A") is None


class TestValidateDatasetRefs:
    def test_accepts_a_handle_from_this_workspace(self):
        validate_dataset_refs({"dataset": {"location": _in_workspace()}}, "ws-A")

    def test_rejects_a_handle_from_another_workspace(self):
        with pytest.raises(Exception, match="outside"):
            validate_dataset_refs(
                {"dataset": {"location": _in_workspace("ws-B")}}, "ws-A"
            )

    def test_rejects_a_sibling_workspace_sharing_a_string_prefix(self):
        """``ws-A2`` must not pass as being inside ``ws-A``."""
        with pytest.raises(Exception, match="outside"):
            validate_dataset_refs(
                {"dataset": {"location": _in_workspace("ws-A2")}}, "ws-A"
            )

    def test_rejects_a_dot_segment_escape(self):
        """``ws-A/../ws-B`` reads as inside ``ws-A`` to a bare startswith."""
        with pytest.raises(Exception, match="outside"):
            validate_dataset_refs(
                {"dataset": {"location": _in_workspace("ws-A/../ws-B")}}, "ws-A"
            )

    @pytest.mark.parametrize(
        "suffix",
        ["/query//abc.parquet", "/%2e%2e/ws-B/abc.parquet", "/q\\..\\ws-B/a"],
        ids=["empty-segment", "encoded-dot-dot", "backslash"],
    )
    def test_rejects_what_the_layout_check_rejects(self, suffix):
        """Same canonical-key rules as ``fangorn.heartwood.utils.workspace_layout``."""
        location = f"s3://{BUCKET}/{DATA_PREFIX}/ws-A{suffix}"
        with pytest.raises(Exception, match="outside"):
            validate_dataset_refs({"dataset": {"location": location}}, "ws-A")

    def test_rejects_another_bucket_entirely(self):
        with pytest.raises(Exception, match="outside"):
            validate_dataset_refs(
                {"dataset": {"location": "s3://someone-elses-bucket/secrets.parquet"}},
                "ws-A",
            )

    def test_rejects_a_non_s3_scheme(self):
        with pytest.raises(Exception, match="s3://"):
            validate_dataset_refs(
                {"dataset": {"location": "/mnt/data.parquet"}}, "ws-A"
            )

    def test_rejects_a_file_url(self):
        with pytest.raises(Exception, match="s3://"):
            validate_dataset_refs(
                {"dataset": {"location": "file:///etc/passwd"}}, "ws-A"
            )

    def test_checks_every_argument_not_just_one_named_dataset(self):
        """The handle shape is recognised under ANY key, per the SDK contract."""
        with pytest.raises(Exception, match="outside"):
            validate_dataset_refs(
                {
                    "dataset": {"location": _in_workspace()},
                    "reference_tracks": {"location": _in_workspace("ws-B")},
                },
                "ws-A",
            )

    def test_ignores_arguments_that_are_not_dataset_handles(self):
        """Plain scalars and dicts without a location pass through untouched."""
        validate_dataset_refs(
            {"threshold": 0.5, "labels": ["a", "b"], "opts": {"mode": "fast"}}, "ws-A"
        )

    def test_refuses_dataset_refs_without_a_configured_bucket(self):
        """Fails CLOSED on an unconfigured boundary.

        This used to pass any ``s3://`` location through on a scheme-only
        check, which is the fail-open direction: the predictor pod holds
        workspace credentials, so an unbounded location is a read primitive for
        everything they reach. A server that cannot compute its own boundary
        refuses instead.
        """
        with patch(
            "fangorn.roots.mlops.capabilities.app.config", MagicMock(s3_bucket="")
        ):
            with pytest.raises(Exception, match="boundary cannot be enforced"):
                validate_dataset_refs(
                    {"dataset": {"location": "s3://any-bucket/any.parquet"}}, "ws-A"
                )
            # The scheme check still runs first, so a local path still reports
            # the more specific error.
            with pytest.raises(Exception, match="s3://"):
                validate_dataset_refs({"dataset": {"location": "/tmp/x"}}, "ws-A")

    def test_non_handle_arguments_still_pass_without_a_bucket(self):
        """Fail-closed applies to dataset REFERENCES, not to every argument —
        a compute capability taking plain scalars is unaffected."""
        with patch(
            "fangorn.roots.mlops.capabilities.app.config", MagicMock(s3_bucket="")
        ):
            validate_dataset_refs({"threshold": 0.5}, "ws-A")

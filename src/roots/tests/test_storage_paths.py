"""Tests for the shared workspace data-prefix formatter.

One formatter backs two independent security gates — the capabilities server's
pre-dispatch check and the predictor pod's ``FANGORN_WORKSPACE_PREFIX``. They
previously interpolated the same f-string separately and drifted, which
rejected every legitimate dataset handle in every deployed environment.
``is_under_prefix`` is the containment test those gates and ``DocumentStorage``
share; both are the data layout of ``fangorn.heartwood.utils.workspace_layout``, with
its canonical-key rules.
"""

from __future__ import annotations

import pytest

from fangorn.heartwood.utils import workspace_data_prefix, workspace_layout_prefixes
from fangorn.roots.core.storage import format_workspace_data_prefix, is_under_prefix


class TestFormatWorkspaceDataPrefix:
    def test_mirrors_the_dataset_key_layout(self):
        assert (
            format_workspace_data_prefix("bkt", "xylem", "ws-1")
            == "s3://bkt/xylem/ws-1"
        )

    def test_returns_none_without_a_bucket(self):
        """``None`` means the boundary is UNKNOWN, so callers fail closed."""
        assert format_workspace_data_prefix("", "xylem", "ws-1") is None
        assert format_workspace_data_prefix(None, "xylem", "ws-1") is None

    def test_never_emits_an_empty_bucket_segment(self):
        """The bug on the deploy side: ``s3:///xylem/ws-1`` is a truthy string
        that looks configured and rejects everything."""
        assert format_workspace_data_prefix("", "xylem", "ws-1") != "s3:///xylem/ws-1"

    def test_tolerates_slashes_around_the_prefix(self):
        """Values come from env vars, where a stray slash is easy to add."""
        assert (
            format_workspace_data_prefix("bkt", "/xylem/", "ws-1")
            == "s3://bkt/xylem/ws-1"
        )

    def test_accepts_a_nested_prefix(self):
        assert (
            format_workspace_data_prefix("bkt", "data/xylem", "ws-1")
            == "s3://bkt/data/xylem/ws-1"
        )

    @pytest.mark.parametrize("workspace_id", ["", "ws/1", "ws-*", "..", "xylem"])
    def test_malformed_workspace_id_has_no_boundary(self, workspace_id):
        assert format_workspace_data_prefix("bkt", "xylem", workspace_id) is None

    def test_is_the_data_layout_of_the_shared_definition(self):
        assert format_workspace_data_prefix("bkt", "xylem", "ws-1") + "/" == (
            workspace_data_prefix("ws-1", bucket="bkt", data_prefix="xylem")
        )
        assert workspace_data_prefix(
            "ws-1", bucket="bkt", data_prefix="xylem"
        ) in workspace_layout_prefixes("ws-1", bucket="bkt", data_prefix="xylem")

    def test_has_no_trailing_slash(self):
        """Callers append ``"/"`` themselves to make the comparison
        boundary-safe, so a trailing slash here would make ``ws-1`` match
        ``ws-10``."""
        assert not format_workspace_data_prefix("bkt", "xylem", "ws-1").endswith("/")


PREFIX = "s3://bkt/xylem/ws-1"


class TestIsUnderPrefix:
    @pytest.mark.parametrize("prefix", [PREFIX, PREFIX + "/"])
    def test_accepts_an_object_inside(self, prefix):
        assert is_under_prefix(f"{PREFIX}/roots-platform-artifacts/a.md", prefix)

    def test_accepts_a_directory_location(self):
        """Iceberg tables are registered by their directory."""
        assert is_under_prefix(f"{PREFIX}/query/tbl/", PREFIX)

    @pytest.mark.parametrize(
        "location",
        [
            pytest.param("s3://bkt/xylem/ws-10/a.parquet", id="sibling-workspace"),
            pytest.param("s3://bkt/xylem/ws-2/a.parquet", id="other-workspace"),
            pytest.param("s3://other/xylem/ws-1/a.parquet", id="other-bucket"),
            pytest.param(PREFIX, id="the-prefix-itself"),
            pytest.param(PREFIX + "/", id="empty-remainder"),
            pytest.param(f"{PREFIX}/../ws-2/a.parquet", id="dot-dot-segment"),
            pytest.param(f"{PREFIX}/q/../../ws-2/a", id="nested-dot-dot"),
            pytest.param(f"{PREFIX}/./a.parquet", id="dot-segment"),
            pytest.param(f"{PREFIX}/a/..", id="trailing-dot-dot"),
            pytest.param(f"{PREFIX}//a.parquet", id="empty-segment"),
            pytest.param(f"{PREFIX}/%2e%2e/ws-2/a", id="encoded-dot-dot"),
            pytest.param(f"{PREFIX}/q%2F..%2Fws-2/a", id="encoded-slash"),
            pytest.param(f"{PREFIX}/q\\..\\ws-2/a", id="backslash"),
        ],
    )
    def test_refuses(self, location):
        assert not is_under_prefix(location, PREFIX)

    def test_allows_dots_inside_a_segment(self):
        """Only whole ``.``/``..`` segments are dot segments."""
        assert is_under_prefix(f"{PREFIX}/q/a..b.parquet", PREFIX)

    @pytest.mark.parametrize("prefix", ["", "/"])
    def test_empty_prefix_admits_nothing(self, prefix):
        assert not is_under_prefix("/etc/passwd", prefix)

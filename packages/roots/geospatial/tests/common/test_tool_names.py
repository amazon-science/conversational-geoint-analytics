"""Tests for length-safe, stable generated tool names."""

import subprocess
import sys

import pytest

from fangorn.heartwood.utils.naming import MAX_TOOL_NAME_LENGTH, validate_tool_name
from fangorn.roots.geospatial.common.tool_names import (
    DIGEST_LENGTH,
    fit_tool_name,
    stable_digest,
    tool_name_budget,
)

SERVER_ID = "roots-geospatial-ogc-usgs"


class TestStableDigest:
    def test_same_across_processes(self):
        """Unlike hash(), the digest does not depend on PYTHONHASHSEED."""
        code = "from fangorn.roots.geospatial.common.tool_names import stable_digest; print(stable_digest('___'))"
        outputs = {
            subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                check=True,
                env={"PYTHONHASHSEED": seed},
            ).stdout.strip()
            for seed in ("1", "2")
        }
        assert outputs == {stable_digest("___")}

    def test_length(self):
        assert len(stable_digest("x")) == DIGEST_LENGTH


class TestFitToolName:
    def test_short_name_unchanged(self):
        assert fit_tool_name("parks", server_id=SERVER_ID) == "parks"

    def test_budget_accounts_for_server_id_and_separator(self):
        assert tool_name_budget(SERVER_ID) == MAX_TOOL_NAME_LENGTH - len(SERVER_ID) - 1
        assert tool_name_budget(None) == MAX_TOOL_NAME_LENGTH

    def test_long_name_fits_qualified_limit(self):
        name = fit_tool_name("A" * 100, server_id=SERVER_ID)

        assert len(f"{SERVER_ID}_{name}") == MAX_TOOL_NAME_LENGTH
        assert validate_tool_name(name)

    def test_truncation_is_stable_and_keeps_prefixes_distinct(self):
        a = "LongLayerName" * 8 + "Alpha"
        b = "LongLayerName" * 8 + "Beta"

        assert fit_tool_name(a, server_id=SERVER_ID) == fit_tool_name(
            a, server_id=SERVER_ID
        )
        assert fit_tool_name(a, server_id=SERVER_ID) != fit_tool_name(
            b, server_id=SERVER_ID
        )
        assert fit_tool_name(a, server_id=SERVER_ID).endswith(stable_digest(a))

    @pytest.mark.parametrize("name", ["parks", "P" * 100])
    def test_dedupe_after_truncation_stays_in_budget(self, name):
        taken: set[str] = set()
        for _ in range(12):
            fitted = fit_tool_name(name, server_id=SERVER_ID, existing=taken)
            assert fitted not in taken
            assert len(fitted) <= tool_name_budget(SERVER_ID)
            taken.add(fitted)

    def test_dedupe_suffix_matches_legacy_scheme(self):
        assert fit_tool_name("parks", server_id=None, existing={"parks"}) == "parks2"

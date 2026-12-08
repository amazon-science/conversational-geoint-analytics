"""ROOTS_DATA_PREFIX names where datasets live, apart from any output prefix."""

import pytest

from fangorn.heartwood.utils import DEFAULT_DATA_PREFIX
from fangorn.roots.core.data_prefix import DataPrefixSettings


class TestDataPrefixSettings:
    def test_defaults_to_the_layout_prefix(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ROOTS_DATA_PREFIX", raising=False)
        assert DataPrefixSettings().data_prefix == DEFAULT_DATA_PREFIX

    def test_reads_the_shared_env_var(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ROOTS_DATA_PREFIX", "custom")
        monkeypatch.setenv("ROOTS_ANALYTICS_S3_PREFIX", "roots-platform-analytics")
        assert DataPrefixSettings().data_prefix == "custom"

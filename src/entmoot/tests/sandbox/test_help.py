"""Tests for the in-sandbox help() SDK introspection."""

from __future__ import annotations

import builtins
from unittest.mock import MagicMock, patch

from fangorn.entmoot.infrastructure.sandbox.sdk.help import build_help
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import build_scoped_namespaces


def _namespaces() -> dict:
    return build_scoped_namespaces(
        ["data", "analytics", "workspace", "artifacts", "tools"], MagicMock()
    )


class TestSdkHelp:
    def test_help_no_args_lists_all_namespaces(self, capsys):
        h = build_help(_namespaces())
        h()
        out = capsys.readouterr().out
        for ns in (
            "data.query",
            "analytics.sql",
            "artifacts.write",
            "tools.call",
        ):
            assert ns in out

    def test_help_by_name_shows_one_namespace(self, capsys):
        h = build_help(_namespaces())
        h("analytics")
        out = capsys.readouterr().out
        assert "analytics.sql(" in out
        assert "analytics.summarize(" in out
        # scoped to that namespace only
        assert "artifacts.write(" not in out

    def test_help_by_instance_shows_one_namespace(self, capsys):
        ns = _namespaces()
        h = build_help(ns)
        h(ns["artifacts"])
        out = capsys.readouterr().out
        assert "artifacts.write(" in out
        assert "data.query(" not in out

    def test_help_falls_through_to_builtin_for_other_objects(self):
        h = build_help(_namespaces())
        # A bound method isn't an SDK namespace → defer to builtin help.
        with patch.object(builtins, "help") as bh:
            h("some string that is not a namespace name")
            bh.assert_called_once()

    def test_help_empty_namespaces_is_graceful(self, capsys):
        h = build_help({})
        h()
        out = capsys.readouterr().out
        assert "No SDK namespaces" in out

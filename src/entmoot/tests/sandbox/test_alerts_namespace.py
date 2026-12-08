"""Tests for the alerts namespace — a script declares its own monitoring state.

The namespace's defining behaviour is that identity is INJECTED, not typed: it
closes over the running script's id, and a missing id (a chat/authoring run with
no saved script) makes a declaration a PREVIEW that persists nothing. That is
what lets the same code be tested inline in chat and recorded for real once
saved, and it is the property most worth locking down.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.alerts import AlertsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker


class _Handle:
    """Stand-in for a WorkspaceObject: exposes ``.id`` like the real handle."""

    def __init__(self, id):
        self.id = id


def _ns(*, script_id="script-1", execution_id="exec-1"):
    inv = MagicMock(spec=SDKToolInvoker)
    inv.invoke = MagicMock(
        return_value={
            "id": "alert-1",
            "name": "severe-quakes",
            "script_id": script_id,
            "state": "alarm",
            "reason": "bad",
        }
    )
    ns = AlertsNamespace(inv, script_id=script_id, execution_id=execution_id)
    return ns, inv


class TestDeclarePersists:
    def test_alarm_calls_set_alert_state_with_injected_ids(self):
        ns, inv = _ns()
        ns.alarm("severe-quakes", reason="18 M6+", details={"count": 18})
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_SetAlertState"
        # The agent typed neither id — the namespace supplied both.
        assert args["script_id"] == "script-1"
        assert args["execution_id"] == "exec-1"
        assert args["name"] == "severe-quakes"
        assert args["state"] == "alarm"
        assert args["reason"] == "18 M6+"
        assert args["details"] == {"count": 18}

    def test_ok_declares_the_ok_state(self):
        ns, inv = _ns()
        result = ns.ok("severe-quakes", reason="nothing above M6")
        assert inv.invoke.call_args[0][1]["state"] == "ok"
        # The stored row read back is the return value; persisted on a real run.
        assert result.persisted is True

    def test_set_accepts_a_computed_state(self):
        ns, inv = _ns()
        ns.set("freshness", "alarm", reason="stale")
        assert inv.invoke.call_args[0][1]["state"] == "alarm"

    def test_set_rejects_a_non_binary_state(self):
        ns, inv = _ns()
        with pytest.raises(ValueError, match="'alarm' or 'ok'"):
            ns.set("freshness", "warning")
        inv.invoke.assert_not_called()

    def test_sources_are_resolved_from_handles_to_id_strings(self):
        ns, inv = _ns()
        ns.alarm("q", sources=[_Handle("ds-a"), {"id": "ds-b"}, "ds-c"])
        ids = inv.invoke.call_args[0][1]["source_dataset_ids"]
        assert ids == ["ds-a", "ds-b", "ds-c"]
        assert all(isinstance(x, str) for x in ids)

    def test_single_source_handle_is_accepted(self):
        ns, inv = _ns()
        ns.alarm("q", sources=_Handle("ds-solo"))
        assert inv.invoke.call_args[0][1]["source_dataset_ids"] == ["ds-solo"]

    def test_empty_name_is_rejected(self):
        ns, inv = _ns()
        with pytest.raises(ValueError, match="name is required"):
            ns.alarm("  ")
        inv.invoke.assert_not_called()


class TestPreviewWhenNoScriptId:
    """No bound script id ⇒ authoring run ⇒ declare previews, persists nothing."""

    def test_alarm_without_script_id_does_not_call_the_tool(self):
        ns, inv = _ns(script_id=None)
        result = ns.alarm("severe-quakes", reason="bad")
        inv.invoke.assert_not_called()
        assert result.persisted is False
        assert result.state == "alarm"
        assert result.alarming is True
        assert result.name == "severe-quakes"

    def test_preview_repr_names_the_next_step(self):
        # What the agent reads back must say it did NOT persist AND how to make
        # it real — otherwise it overclaims a live monitor from a chat preview.
        ns, _ = _ns(script_id=None)
        text = repr(ns.alarm("severe-quakes", reason="bad"))
        assert "PREVIEW" in text and "NOT" in text
        assert "scripts.write" in text  # the prescribed next action

    def test_ok_without_script_id_previews_too(self):
        ns, inv = _ns(script_id=None)
        result = ns.ok("severe-quakes", reason="fine")
        inv.invoke.assert_not_called()
        assert result.persisted is False
        assert result.alarming is False

    def test_empty_string_script_id_is_treated_as_no_script(self):
        ns, inv = _ns(script_id="")
        ns.alarm("q")
        inv.invoke.assert_not_called()

    def test_clear_without_script_id_previews_too(self):
        ns, inv = _ns(script_id=None)
        result = ns.clear("severe-quakes")
        inv.invoke.assert_not_called()
        assert result.persisted is False
        assert result.name == "severe-quakes"


class TestClear:
    """alerts.clear retires a monitor by name — the script-facing delete."""

    def test_clear_calls_the_clear_tool_with_injected_script_id(self):
        ns, inv = _ns()
        inv.invoke = MagicMock(return_value={"cleared": True, "name": "severe-quakes"})
        result = ns.clear("severe-quakes")
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_ClearAlertState"
        assert args == {"script_id": "script-1", "name": "severe-quakes"}
        assert result.persisted is True
        # clear leaves no state — the monitor is gone, not ok/alarm.
        assert result.state is None

    def test_clear_rejects_an_empty_name(self):
        ns, inv = _ns()
        with pytest.raises(ValueError, match="name is required"):
            ns.clear("  ")
        inv.invoke.assert_not_called()


class TestBoundedDetails:
    """Inline evidence is capped so it can't relocate pollution into Postgres."""

    def test_oversized_details_are_truncated_not_raised(self):
        ns, inv = _ns()
        huge = {"rows": ["x" * 1000 for _ in range(200)]}  # well over 64KB
        ns.alarm("q", details=huge)
        sent = inv.invoke.call_args[0][1]["details"]
        assert "_truncated" in sent
        assert "rows" not in sent

    def test_unserializable_details_are_replaced_not_raised(self):
        ns, inv = _ns()
        ns.alarm("q", details={"obj": object()})
        sent = inv.invoke.call_args[0][1]["details"]
        assert "_truncated" in sent

    def test_small_details_pass_through_intact(self):
        ns, inv = _ns()
        ns.alarm("q", details={"count": 3, "top": ["a", "b"]})
        assert inv.invoke.call_args[0][1]["details"] == {"count": 3, "top": ["a", "b"]}


class TestGetReadsStoredState:
    def test_get_defaults_to_the_bound_script(self):
        ns, inv = _ns()
        inv.invoke.return_value = {
            "alerts": [{"name": "m", "state": "alarm", "reason": "bad"}]
        }
        out = ns.get()
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_GetAlertState"
        assert args == {"script_id": "script-1"}
        assert out[0].alarming is True

    def test_get_by_name_and_explicit_script(self):
        ns, inv = _ns(script_id=None)
        inv.invoke.return_value = {"alerts": []}
        assert ns.get("m", script="script-9") == []
        assert inv.invoke.call_args[0][1] == {"script_id": "script-9", "name": "m"}

    def test_get_without_any_script_raises(self):
        ns, _ = _ns(script_id=None)
        with pytest.raises(ValueError, match="needs a script"):
            ns.get()

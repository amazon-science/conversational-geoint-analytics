"""Tests for the scripts namespace — save/run/schedule authored code.

The scripts.* verbs are the agent-facing surface for saved scripts: the agent
authors the code, and write/invoke/schedule persist / run / cron it. They map
onto the in-process ``entmoot-local_*`` verbs by qualified name (the agent never
types those), and hand back a saved-script handle rather than a hand-typed id.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk._refs import handle_size, resolve_id
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.results import ScriptRef
from fangorn.entmoot.infrastructure.sandbox.sdk.scripts import (
    ScriptsNamespace,
    _extract_id,
)


def _ns():
    inv = MagicMock(spec=SDKToolInvoker)
    inv.invoke = MagicMock(return_value={"id": "plan-1", "name": "s"})
    return ScriptsNamespace(inv), inv


class _Handle:
    """Stand-in for the saved-script handle: exposes ``.id``."""

    def __init__(self, id):
        self.id = id


class TestWrite:
    def test_maps_to_save_script_tool(self):
        s, inv = _ns()
        s.write("weekly", "x = 1", description="does a thing")
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_SaveScript"
        assert args["name"] == "weekly"
        assert args["code"] == "x = 1"
        assert args["description"] == "does a thing"

    def test_omits_optional_args_when_absent(self):
        s, inv = _ns()
        s.write("bare", "y = 2")
        args = inv.invoke.call_args[0][1]
        # No empty description / params keys sent when not provided.
        assert "description" not in args
        assert "params" not in args

    def test_params_forwarded(self):
        s, inv = _ns()
        s.write("p", "z = $params.n", params={"n": "7d"})
        args = inv.invoke.call_args[0][1]
        assert args["params"] == {"n": "7d"}

    def test_returns_typed_scriptref_handle_not_raw_dict(self):
        """write() returns a ScriptRef, so `saved.name`/`saved.id` work.

        The tool returns a flat dict; a raw dict here made the agent's
        `saved.name` raise AttributeError → re-save → duplicate. The handle
        fixes that and still resolves back through _extract_id.
        """
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "id": "script-xyz",
                "name": "weekly",
                "schedule_enabled": False,
            }
        )
        ref = s.write("weekly", "x = 1")
        assert ref.id == "script-xyz"
        assert ref.name == "weekly"
        assert ref.schedule_enabled is False
        assert ref["id"] == "script-xyz"  # dict habit self-heals
        assert _extract_id(ref) == "script-xyz"  # resolves back for invoke/schedule
        # The repr the agent reads back names the next steps, so it edits in
        # place (not a duplicate) and remembers the verify run.
        text = repr(ref)
        assert "scripts.update(this)" in text  # edit THIS script, not a dupe
        assert "scripts.invoke" in text  # verify before scheduling

    def test_bad_attr_guess_self_heals_with_hint(self):
        """A wrong field guess names the real fields instead of a bare error."""
        s, inv = _ns()
        inv.invoke = MagicMock(return_value={"id": "script-1", "name": "n"})
        ref = s.write("n", "x = 1")
        with pytest.raises(AttributeError) as exc:
            _ = ref.title  # the exact miss seen on live traces
        assert "name" in str(exc.value)  # hint points at the real field


class TestWriteNeverCarriesAnId:
    """``write`` is always a CREATE from the client's side — it sends no
    script_id, so authoring several distinct scripts in one session can never
    overwrite a sibling.

    Dedup is the SERVER's job (SaveScript resolves an existing script by
    (workspace, name) and reuses that id), so a same-named re-save updates in
    place while distinct names stay distinct scripts. An in-place EDIT the agent
    intends is expressed with ``scripts.update(handle, ...)``, which carries the
    id explicitly — not by the namespace silently remembering "the last script",
    which conflated two different scripts when one agent authored several.
    """

    def test_write_sends_no_script_id_even_after_a_prior_write(self):
        s, inv = _ns()
        inv.invoke = MagicMock(return_value={"id": "script-A", "name": "wildfire"})
        s.write("wildfire", "x = 1")
        # A SECOND, differently-named script in the same session is a NEW script,
        # not an edit of the first — write must not carry the first one's id.
        s.write("earthquake", "y = 2")
        _, args = inv.invoke.call_args[0]
        assert "script_id" not in args, (
            "write must never carry a session-remembered id — that overwrote a "
            "sibling script when one agent authored several"
        )
        assert args["name"] == "earthquake"

    def test_update_is_the_in_place_edit_and_carries_the_handle_id(self):
        s, inv = _ns()
        inv.invoke = MagicMock(return_value={"id": "script-A", "name": "renamed"})
        s.update(_Handle("script-A"), "renamed", "x = 2")
        assert inv.invoke.call_args[0][1]["script_id"] == "script-A"


class TestUpdate:
    def test_forwards_the_existing_stable_id(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "id": "script-existing",
                "name": "renamed",
                "schedule_enabled": True,
            }
        )

        ref = s.update(
            _Handle("script-existing"),
            "renamed",
            "x = 2",
            params={},
            description="updated",
        )

        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_SaveScript"
        assert args == {
            "script_id": "script-existing",
            "name": "renamed",
            "code": "x = 2",
            "params": {},
            "description": "updated",
        }
        assert ref.id == "script-existing"


class TestList:
    """scripts.list() is the discovery verb — find an existing script by name so
    the agent invokes/schedules it instead of re-writing a duplicate (the live
    duplicate-explosion root cause: scripts.list didn't exist, the agent's call
    AttributeError'd, and it 'recreated' the script)."""

    def test_maps_to_list_tool(self):
        s, inv = _ns()
        inv.invoke = MagicMock(return_value={"scripts": []})
        s.list()
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_ListScripts"
        assert args == {}

    def test_returns_typed_handles_not_raw_dicts(self):
        """Symmetric with every other scripts.* verb, and self-healing.

        A raw dict dead-ends a near-miss key (`row["schedule"]` -> bare KeyError
        with no hint); a ScriptRef names the field the agent meant. The handle can
        also be passed straight back to invoke/schedule.
        """
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "scripts": [
                    {"id": "script-1", "name": "quakes", "last_run_at": "2026-01-01"},
                    {"id": "script-2", "name": "fires"},
                ]
            }
        )
        rows = s.list()
        assert all(isinstance(r, ScriptRef) for r in rows)
        assert [r.id for r in rows] == ["script-1", "script-2"]
        # The agent's dict habit still works (SDKResult.__getitem__) ...
        assert rows[0]["name"] == "quakes"
        # ... and a field the model doesn't declare still round-trips.
        assert rows[0].get("last_run_at") == "2026-01-01"

    def test_a_near_miss_field_names_the_real_one(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={"scripts": [{"id": "script-1", "name": "quakes"}]}
        )
        row = s.list()[0]
        with pytest.raises(AttributeError, match="cron_schedule"):
            _ = row.schedule

    def test_name_filter_is_case_insensitive_exact_match(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "scripts": [
                    {"id": "script-1", "name": "Quake Counts"},
                    {"id": "script-2", "name": "quake counts"},
                    {"id": "script-3", "name": "Fires"},
                ]
            }
        )
        found = s.list(name="quake counts")
        assert {r["id"] for r in found} == {"script-1", "script-2"}

    def test_empty_workspace_returns_empty_list(self):
        s, inv = _ns()
        inv.invoke = MagicMock(return_value={"scripts": []})
        assert s.list() == []
        assert s.list(name="anything") == []

    def test_malformed_result_degrades_to_empty(self):
        # A non-dict / missing-key result must not raise — the agent gets [].
        s, inv = _ns()
        inv.invoke = MagicMock(return_value="unexpected")
        assert s.list() == []

    @pytest.mark.parametrize(
        "payload",
        [
            None,
            {},
            [],
            {"scripts": None},
            {"scripts": "oops"},
            {"scripts": 7},
            {"rows": [{"id": "s1"}]},
        ],
    )
    def test_every_payload_shape_yields_a_LIST(self, payload):
        """The return type is invariant, whatever the tool sends back.

        `.get("scripts", [])` hands back whatever sits under the key, so a null or
        scalar payload escaped as-is and the agent's `for s in scripts:` /
        `len(scripts)` blew up one frame later — the return-shape mismatch that is
        this codebase's most reliable source of agent thrash. The degenerate
        answer to "which scripts exist" is "none", never None.
        """
        s, inv = _ns()
        inv.invoke = MagicMock(return_value=payload)
        assert s.list() == []
        assert s.list(name="anything") == []

    def test_unusable_entries_are_dropped_not_returned(self):
        # Junk elements and a row with no `id` are skipped rather than raising:
        # "which scripts exist" degrades to fewer rows, never to an exception
        # mid-listing.
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "scripts": [
                    {"id": "s1", "name": "a"},
                    "junk",
                    None,
                    5,
                    {"name": "no id"},
                ]
            }
        )
        rows = s.list()
        assert [r.id for r in rows] == ["s1"]


class TestGet:
    def test_loads_full_script_through_get_tool(self):
        scripts, invoker = _ns()
        invoker.invoke = MagicMock(
            return_value={
                "id": "script-1",
                "name": "quakes",
                "code": "print(params['window'])",
                "params": {"window": "24h"},
                "sdk_scopes": ["data"],
            }
        )

        result = scripts.get(_Handle("script-1"))

        assert invoker.invoke.call_args.args == (
            "entmoot-local_GetScript",
            {"script_id": "script-1"},
        )
        assert result.id == "script-1"
        assert result.params == {"window": "24h"}
        assert result.sdk_scopes == ["data"]


class TestInvoke:
    def test_maps_to_execute_and_extracts_handle_id(self):
        s, inv = _ns()
        s.invoke(_Handle("script-abc"))
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_ExecuteScript"
        assert args["script_id"] == "script-abc"
        assert args["wait_for_completion"] is True

    def test_param_overrides_and_no_wait(self):
        s, inv = _ns()
        s.invoke("script-xyz", params={"n": "1d"}, wait=False)
        args = inv.invoke.call_args[0][1]
        assert args["script_id"] == "script-xyz"
        assert args["wait_for_completion"] is False
        assert args["parameter_overrides"] == {"n": "1d"}

    def test_omits_overrides_when_absent(self):
        s, inv = _ns()
        s.invoke("script-xyz")
        assert "parameter_overrides" not in inv.invoke.call_args[0][1]


class TestUnschedule:
    """scripts.unschedule turns a schedule OFF.

    Without this verb a scheduled script fired forever — ScheduleScript hardcodes
    enabled=True and there was no way back, so "stop running this every minute"
    was unsatisfiable except by deleting the script (found by a live drive).
    """

    def test_maps_to_unschedule_tool_with_the_handle_id(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={"id": "script-abc", "schedule_enabled": False}
        )
        s.unschedule(_Handle("script-abc"))
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_UnscheduleScript"
        assert args == {"script_id": "script-abc"}

    def test_returns_a_disabled_schedule_result(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={"id": "script-abc", "schedule_enabled": False}
        )
        res = s.unschedule("script-abc")
        assert res.enabled is False
        assert res.cron is None
        assert res.script_id == "script-abc"

    def test_accepts_a_bare_id_or_a_ref_dict(self):
        s, inv = _ns()
        inv.invoke = MagicMock(return_value={"schedule_enabled": False})
        s.unschedule({"id": "script-xyz"})
        assert inv.invoke.call_args[0][1] == {"script_id": "script-xyz"}


class TestSchedule:
    def test_maps_to_schedule_tool(self):
        s, inv = _ns()
        s.schedule(_Handle("script-1"), cron="0 6 * * 1", timezone="America/New_York")
        name, args = inv.invoke.call_args[0]
        assert name == "entmoot-local_ScheduleScript"
        assert args["script_id"] == "script-1"
        assert args["cron_schedule"] == "0 6 * * 1"
        assert args["schedule_timezone"] == "America/New_York"

    def test_timezone_defaults_utc(self):
        s, inv = _ns()
        s.schedule("script-1", cron="* * * * *")
        assert inv.invoke.call_args[0][1]["schedule_timezone"] == "UTC"


class TestTypedResults:
    """invoke/schedule/check return typed handles, not raw dicts — the agent
    reads ``.ok``/``.failed``/``.cron`` instead of string-indexing a dict (the
    same anti-hallucination move as WorkspaceObject). Dict habit still self-heals
    (``r["status"]`` / ``r.get(...)``) so the old shape never dead-ends."""

    def test_invoke_returns_typed_run_result(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "execution_id": "exec-1",
                "script_id": "script-1",
                "status": "completed",
                "output_summary": "wrote 3 datasets",
            }
        )
        run = s.invoke("script-1")
        assert run.ok is True
        assert run.failed is False
        assert run.status == "completed"
        assert run.script_id == "script-1"
        assert run.output_summary == "wrote 3 datasets"
        # dict habit still works
        assert run["status"] == "completed"
        assert run.get("execution_id") == "exec-1"
        assert "status" in run

    def test_invoke_exposes_produced_dataset_refs(self):
        """run.outputs / run.output name the datasets the run produced.

        The recorded plans-as-code blocker: ScriptRunResult had only free-text
        output_summary, so the agent burned tool calls hunting the produced
        dataset. output_refs threads them through so the agent reads them.
        """
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "execution_id": "exec-1",
                "script_id": "script-1",
                "status": "completed",
                "output_refs": [{"id": "ds-1"}, {"id": "ds-2", "title": "latest"}],
            }
        )
        run = s.invoke("script-1")
        assert run.outputs == [{"id": "ds-1"}, {"id": "ds-2", "title": "latest"}]
        # .output is the last (most-relevant) ref — mirrors executor's output_ref.
        assert run.output == {"id": "ds-2", "title": "latest"}
        assert run.output["id"] == "ds-2"

    def test_invoke_output_is_none_when_no_datasets(self):
        """A run that produced nothing has .output None and .outputs empty —
        not a KeyError, the exact failure the accessor removes."""
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={"script_id": "script-1", "status": "completed"}
        )
        run = s.invoke("script-1")
        assert run.outputs == []
        assert run.output is None

    def test_invoke_tolerates_explicit_null_output_refs(self):
        """The status endpoint returns ``output_refs: null`` (its list|None
        field) for a no-output run — the tool passes that through verbatim, so
        ScriptRunResult must coerce the explicit None to [] rather than raising
        a ValidationError. This was a live blocker: scripts.invoke() crashed on
        every run that registered no output, sending the agent hunting."""
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "execution_id": "exec-1",
                "script_id": "script-1",
                "status": "completed",
                "output_refs": None,
            }
        )
        run = s.invoke("script-1")
        assert run.ok is True
        assert run.outputs == []
        assert run.output is None

    def test_invoke_failed_run_exposes_error(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "script_id": "script-1",
                "status": "failed",
                "error": "Traceback ...\nKeyError: 'mag'",
            }
        )
        run = s.invoke("script-1")
        assert run.failed is True
        assert run.ok is False
        assert "KeyError" in run.error
        assert "FAILED" in repr(run)

    def test_schedule_returns_typed_schedule_result(self):
        s, inv = _ns()
        inv.invoke = MagicMock(
            return_value={
                "id": "script-1",
                "cron_schedule": "0 6 * * 1",
                "schedule_timezone": "UTC",
                "schedule_enabled": True,
            }
        )
        sched = s.schedule("script-1", cron="0 6 * * 1")
        assert sched.cron == "0 6 * * 1"
        assert sched.timezone == "UTC"
        assert sched.enabled is True
        assert sched["cron"] == "0 6 * * 1"  # dict habit
        assert "0 6 * * 1" in repr(sched)

    def test_check_returns_typed_result(self):
        s, _ = _ns()
        chk = s.check("x = $params.n", params={"n": 5})
        assert chk.ok is True
        assert chk.errors == []
        # dict habit still works (existing callers used r["ok"])
        assert chk["ok"] is True
        assert "ok" in repr(chk)


class TestCheck:
    """scripts.check is a local, side-effect-free pre-flight — no tool call."""

    def test_valid_code_with_params_ok(self):
        s, inv = _ns()
        r = s.check("x = $params.n + 1\nprint(x)", params={"n": 5})
        assert r["ok"] is True
        assert r["errors"] == []
        inv.invoke.assert_not_called()  # never hits a tool

    def test_missing_param_is_error(self):
        s, _ = _ns()
        r = s.check("y = $params.window", params={})
        assert r["ok"] is False
        assert any("window" in e for e in r["errors"])

    def test_syntax_error_reported(self):
        s, _ = _ns()
        r = s.check("def broken(:\n  pass")
        assert r["ok"] is False
        assert any("SyntaxError" in e for e in r["errors"])

    def test_param_substituted_before_parse(self):
        # $ is not valid Python; check must substitute $params.* before ast.parse
        # (mirrors the executor), so a body that only "breaks" due to the literal
        # $ must still parse once the value is filled in.
        s, _ = _ns()
        r = s.check("df = data.q(timespan=$params.t)", params={"t": "7d"})
        assert r["ok"] is True

    def test_unused_param_is_warning_not_error(self):
        s, _ = _ns()
        r = s.check("x = 1", params={"n": 5})
        assert r["ok"] is True
        assert any("never referenced" in w for w in r["warnings"])

    def test_empty_code_rejected(self):
        s, _ = _ns()
        r = s.check("   ")
        assert r["ok"] is False


class TestExtractIdGuard:
    class _NoId:
        pass

    @pytest.mark.parametrize(
        "bad",
        [_NoId(), {"title": "x"}, {"id": ""}, "", None],
    )
    def test_invalid_handle_raises_with_guidance(self, bad):
        with pytest.raises(ValueError, match="scripts.write"):
            _extract_id(bad)

    def test_handle_dict_and_bare_id_all_work(self):
        assert _extract_id(_Handle("plan-h")) == "plan-h"
        assert _extract_id({"id": "plan-d"}) == "plan-d"
        assert _extract_id("plan-s") == "plan-s"


class TestResolveIdShared:
    """The shared resolver both scripts._extract_id and artifacts._extract_id wrap.

    One resolution, caller-specific guidance passed in — this pins that the two
    namespaces can't drift (they were near-verbatim copies before)."""

    @pytest.mark.parametrize(
        "value,expected",
        [
            (_Handle("plan-h"), "plan-h"),  # handle with .id
            ({"id": "plan-d"}, "plan-d"),  # ref dict
            ("plan-s", "plan-s"),  # bare id string
            ("  plan-w  ", "  plan-w  "),  # non-empty preserved verbatim
        ],
    )
    def test_resolves_every_handle_shape(self, value, expected):
        assert resolve_id(value, prefix="P.") == expected

    @pytest.mark.parametrize(
        "bad",
        [object(), {"title": "x"}, {"id": ""}, {"id": "   "}, "", "   ", None],
    )
    def test_unresolvable_raises_with_prefix(self, bad):
        with pytest.raises(ValueError, match="Custom prefix here."):
            resolve_id(bad, prefix="Custom prefix here.")

    def test_error_appends_suffix_when_given(self):
        with pytest.raises(ValueError, match="prefix. Got .* Do the fix."):
            resolve_id(object(), prefix="prefix.", suffix="Do the fix.")

    def test_error_omits_suffix_when_absent(self):
        with pytest.raises(ValueError) as exc:
            resolve_id(None, prefix="just a prefix.")
        # No trailing suffix sentence when none is supplied.
        assert str(exc.value).endswith("no usable id.")

    def test_error_names_the_offending_type(self):
        with pytest.raises(ValueError, match="Got int with no usable id"):
            resolve_id(7, prefix="p.")


class TestHandleSizeShared:
    """The shared row-count ladder behind analytics.preview's empty-frame
    short-circuit and geo.correlate's empty-input guard. Only observable
    emptiness counts; a bare id / unknown size is None (never a guess)."""

    @pytest.mark.parametrize(
        "value,expected",
        [
            (_Handle("plan-h"), None),  # handle with no size attr → unknown
            ({"id": "d", "size": 0}, 0),
            ({"id": "d", "size": 519}, 519),
            ("bare-id", None),  # a string carries no count
            ({"id": "d"}, None),  # dict without size
            ({"id": "d", "size": "nope"}, None),  # unparseable → unknown
        ],
    )
    def test_handle_size(self, value, expected):
        assert handle_size(value) == expected

    def test_zero_size_handle_reads_as_empty(self):
        class _Sized:
            id = "d"
            size = 0

        assert handle_size(_Sized()) == 0


class TestAttributeHintNamesTheRealField:
    """A wrong attribute guess must name the field the agent probably meant.

    ``difflib`` alone handles misspellings but misses the commonest real shape:
    the agent reaches for the natural WORD and the field EXTENDS it (``.cron`` for
    ``cron_schedule``). A containment pass covers that whole class without
    per-guess aliases.
    """

    def _ref(self) -> ScriptRef:
        return ScriptRef(
            id="script-1",
            name="daily",
            schedule_enabled=True,
            cron_schedule="0 6 * * *",
            next_run_at="2026-08-19T06:00:00Z",
        )

    def test_a_prefix_guess_names_the_extending_field(self):
        with pytest.raises(AttributeError, match="Did you mean: cron_schedule"):
            self._ref().cron

    def test_a_suffix_trimmed_guess_still_resolves(self):
        with pytest.raises(AttributeError, match="Did you mean: next_run_at"):
            self._ref().next_run

    def test_a_misspelling_still_uses_difflib(self):
        with pytest.raises(AttributeError, match="Did you mean:.*cron_schedule"):
            self._ref().cron_schedul

    def test_an_unrelated_guess_still_lists_the_fields(self):
        with pytest.raises(AttributeError, match="Available:.*cron_schedule"):
            self._ref().wingspan

    def test_a_real_field_is_untouched(self):
        assert self._ref().cron_schedule == "0 6 * * *"

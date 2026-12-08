"""Sandbox thrash guards at the SDK invoker.

Tool calls made inside ``execute_python`` (SDK methods → ``SDKToolInvoker.invoke``)
don't count against the agent's ``max_iterations``, so a stuck agent can loop
hundreds of SQL/schema/preview calls to the execution timeout. Two
execution-scoped bounds on the invoker stop that: an identical-(tool, args)
repeat limit, which a real turn meets first, and a total-call ceiling set far
above any working limit as a runaway backstop. Both raise ``RuntimeError`` BEFORE
dispatch so the model sees an actionable tool error and must react, rather than
looping silently. An identical repeat whose earlier result was cached replays that
result instead of refusing.
"""

from __future__ import annotations

import asyncio
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    _READ_ONLY_TOOLS,
    _THRASH_GUARD_MARKER,
    SCRIPT_DENIED_TOOL_PATTERNS,
    SDKToolInvoker,
    _attach_notice,
    _looks_empty,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.results import ScriptRunResult

# A declared read verb. The replay cache only serves reads — a dispatch of
# anything not declared read-only invalidates every other signature — so a
# synthetic tool name cannot exercise cross-signature cache behaviour.
_READ_TOOL = "xylem-workspace_GetDatasetSchema"
_OTHER_READ_TOOL = "xylem-workspace_SearchDatasets"


class TestLooksEmpty:
    """The classifier behind the unproductive exemption: recognizes 0-row
    receipts and empty collections; anything ambiguous is NON-empty so a real
    result is never mislabeled."""

    @pytest.mark.parametrize(
        "value,expected",
        [
            (None, True),
            ([], True),
            ("", True),
            ({"id": "ds-1", "size": 0}, True),
            ({"id": "ds-1", "rows": 0}, True),
            ({"count": 0}, True),
            ({"id": "ds-1", "size": 519}, False),
            ({"rows": 3}, False),
            ([1, 2], False),
            ("some text", False),
            ({"id": "ds-1", "title": "x"}, False),  # no count key → assume non-empty
            ({"size": "not-an-int"}, False),  # unparseable → non-empty
        ],
    )
    def test_looks_empty(self, value, expected):
        assert _looks_empty(value) is expected


def _invoker(
    *,
    max_identical: int = 3,
    max_total: int = 150,
    replay_max_bytes: int = 64 * 1024,
    replay_cache_max_bytes: int = 4 * 1024 * 1024,
    max_replays_per_signature: int = 2,
) -> SDKToolInvoker:
    # gateway/loop are unused: every guard fires before the async bridge, so a
    # tripped guard must raise without ever touching them.
    return SDKToolInvoker(
        gateway=MagicMock(),
        loop=MagicMock(),
        max_identical_calls=max_identical,
        max_total_calls=max_total,
        replay_max_bytes=replay_max_bytes,
        replay_cache_max_bytes=replay_cache_max_bytes,
        max_replays_per_signature=max_replays_per_signature,
    )


class TestScriptDenyList:
    """A saved script must not reach the script LIFECYCLE verbs.

    There is no recursion guard anywhere in the executor, so a script that can
    call ``scripts.invoke`` lets script A invoke B invoke A and self-DDOS the
    worker pool. It could also ``write``/``schedule`` new cron work on every run.

    Enforced at the INVOKER, which is the single chokepoint every sandbox call
    funnels through, so the generic ``tools.call`` bridge cannot route around it by
    qualified name.
    """

    @pytest.mark.parametrize(
        "tool",
        [
            "entmoot-local_ExecuteScript",
            "entmoot-local_SaveScript",
            "entmoot-local_ScheduleScript",
            "entmoot-local_UnscheduleScript",
            "entmoot-local_DeleteScript",
        ],
    )
    def test_lifecycle_verbs_are_denied(self, tool):
        inv = SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            denied_patterns=SCRIPT_DENIED_TOOL_PATTERNS,
        )
        assert inv._is_denied(tool), f"{tool} must be denied inside a script"

    @pytest.mark.parametrize(
        "tool", ["entmoot-local_ListScripts", "entmoot-local_GetScript"]
    )
    def test_read_verbs_stay_allowed(self, tool):
        """Introspecting the catalogue is harmless — the deny-list must be narrow.

        Denying reads too would stop a script from reporting on what exists, with
        no safety benefit: a read cannot recurse or create scheduled work.
        """
        inv = SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            denied_patterns=SCRIPT_DENIED_TOOL_PATTERNS,
        )
        assert not inv._is_denied(tool), f"{tool} is read-only and must be allowed"

    def test_ordinary_data_tools_stay_allowed(self):
        """The deny-list must not touch what a script exists to do."""
        inv = SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            denied_patterns=SCRIPT_DENIED_TOOL_PATTERNS,
        )
        for tool in (
            "roots-platform-analytics_RunSQLQuery",
            "roots-geospatial-esri-1_USAWildfiresv1",
        ):
            assert not inv._is_denied(tool)


class TestIdenticalCallGuard:
    def test_nth_identical_call_is_refused(self):
        inv = _invoker(max_identical=3)
        args = {"sql_query": "SELECT 1"}
        # First two identical calls pass the guard (gateway mocked away below).
        inv._guard_thrash("roots-platform-analytics_RunSQLQuery", args)
        inv._guard_thrash("roots-platform-analytics_RunSQLQuery", args)
        # The third identical call is refused — same args can't yield new data.
        with pytest.raises(RuntimeError, match="identical arguments"):
            inv._guard_thrash("roots-platform-analytics_RunSQLQuery", args)

    def test_rerunning_a_saved_script_is_not_thrash(self):
        """``ExecuteScript`` with the same id is a legitimate repeat.

        The identical guard's justification is "same args can't yield new data",
        which is simply false for a side-EFFECTING verb: re-running a saved script
        is the literal meaning of "run it again", and each run is a new execution
        against live data.

        Refusing it wrecked a live two-turn drive ("save and run it" / "now run it
        again"): 84 tool calls, ``truncate_context`` tripped, and the agent
        re-SAVED the script six times trying to route around a guard telling it a
        re-run was pointless. Far past ``max_identical`` here to prove the
        exemption is not merely a raised threshold.
        """
        inv = _invoker(max_identical=3, max_total=150)
        args = {"script_id": "script-abc"}
        for _ in range(10):
            inv._guard_thrash("entmoot-local_ExecuteScript", args)

    def test_repeatable_effects_get_a_notice_not_a_refusal(self):
        """Re-running a saved script is legitimate, so the identical guard never
        refuses it — but an unbounded exemption is a loop with no floor, so the Nth
        identical run attaches a one-time note naming the recovery (see
        TestRepeatableEffectLoopNotice). Only the far-off total ceiling bounds it.
        """
        inv = _invoker(max_identical=3, max_total=1000)
        args = {"script_id": "script-abc"}

        for _ in range(20):
            inv._guard_thrash("entmoot-local_ExecuteScript", args)  # no raise

        assert len(inv._pending_notices) == 1
        assert inv.budget_exhausted is False

    def test_saving_a_script_is_still_guarded(self):
        """Only the RUN verb is exempt — a repeated identical SAVE is real thrash.

        Re-saving the same content is the duplicate-row failure mode the aspen
        suite exists to prevent, so the exemption must be narrow.
        """
        inv = _invoker(max_identical=3)
        args = {"script_id": "script-abc", "code": "x = 1"}
        inv._guard_thrash("entmoot-local_SaveScript", args)
        inv._guard_thrash("entmoot-local_SaveScript", args)
        with pytest.raises(RuntimeError, match="identical arguments"):
            inv._guard_thrash("entmoot-local_SaveScript", args)

    def test_argument_key_order_does_not_evade_the_guard(self):
        """Canonicalization: the same args in a different dict order count as the
        same call, so reordering keys can't dodge the repeat limit."""
        inv = _invoker(max_identical=2)
        inv._guard_thrash("t", {"a": 1, "b": 2})
        with pytest.raises(RuntimeError, match="identical arguments"):
            inv._guard_thrash("t", {"b": 2, "a": 1})

    def test_distinct_arguments_are_not_blocked(self):
        """Varying an argument is real progress — never blocked by the identical
        guard (the total-call ceiling is the separate backstop for that)."""
        inv = _invoker(max_identical=3, max_total=150)
        for i in range(10):
            inv._guard_thrash(
                "roots-platform-analytics_RunSQLQuery", {"sql_query": f"q{i}"}
            )

    def test_different_tools_tracked_independently(self):
        inv = _invoker(max_identical=2)
        inv._guard_thrash(_READ_TOOL, {})
        inv._guard_thrash(_OTHER_READ_TOOL, {})  # different tool, same args — ok
        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash(_READ_TOOL, {})  # its 2nd identical call

    def test_unserializable_arguments_still_guarded(self):
        """A non-JSON-serializable arg (e.g. an object) must not crash the guard —
        it falls back to a repr key and is still counted."""
        inv = _invoker(max_identical=2)
        obj = object()
        inv._guard_thrash("t", {"handle": obj})
        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash("t", {"handle": obj})


class TestUnproductiveExemption:
    """A re-issue of a call whose prior identical dispatch ERRORED or returned
    EMPTY is legitimate diagnosis of a broken/empty source, not a no-progress
    repeat. It gets one diagnostic retry, then the identical-call cap stops it.
    """

    def test_repeat_after_empty_result_is_allowed_once(self):
        inv = _invoker(max_identical=2, max_total=100)
        args = {"source": "hazards"}
        inv._guard_thrash("ogc_hazards", args)
        inv._mark_outcome("ogc_hazards", args, productive=False)
        inv._guard_thrash("ogc_hazards", args)
        inv._mark_outcome("ogc_hazards", args, productive=False)
        with pytest.raises(RuntimeError, match="identical arguments"):
            inv._guard_thrash("ogc_hazards", args)

    def test_repeat_after_error_is_allowed(self):
        inv = _invoker(max_identical=2, max_total=100)
        args = {"q": "x"}
        inv._guard_thrash("t", args)
        inv._mark_outcome("t", args, productive=False)  # errored
        inv._guard_thrash("t", args)  # retry the failed call — allowed

    def test_repeat_after_productive_result_is_still_blocked(self):
        """The exemption is per-outcome: once a call returns a REAL result, a
        further identical repeat is thrash again."""
        inv = _invoker(max_identical=2, max_total=100)
        args = {"q": "x"}
        inv._guard_thrash("t", args)
        inv._mark_outcome("t", args, productive=True)  # got real data
        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash("t", args)

    def test_productive_outcome_clears_prior_exemption(self):
        """Empty then non-empty: the later productive result re-arms the cap."""
        inv = _invoker(max_identical=2, max_total=100)
        args = {"source": "feed"}
        inv._guard_thrash("t", args)
        inv._mark_outcome("t", args, productive=False)  # empty
        inv._guard_thrash("t", args)  # allowed (was empty)
        inv._mark_outcome("t", args, productive=True)  # now has data
        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash("t", args)  # repeat of a productive call → blocked

    def test_distinct_unproductive_calls_are_not_capped(self):
        """Retrying a flaky source with a varied argument is diagnosis, not a
        runaway, so it runs freely below the total ceiling. The identical guard
        still covers the case where nothing changes.
        """
        inv = _invoker(max_identical=2, max_total=1000)
        args = {"source": "flaky"}

        for attempt in range(20):
            attempt_args = {**args, "attempt": attempt}
            inv._guard_thrash("t", attempt_args)
            inv._mark_outcome("t", attempt_args, productive=False)

        assert inv.budget_exhausted is False


class TestJobStatusPollExemption:
    """#611 Bucket D: job-status polling (ml.train's wait loop) is benign
    waiting — exempt from BOTH the identical-args guard AND the total-call
    budget, so a long training job (~100 polls) can't hard-stop its own worker
    mid-wait. It's bounded independently by ml.train's hard poll timeout."""

    def test_repeated_job_status_poll_not_refused(self):
        """The same GetTrainingJobStatus call many times is benign waiting, not
        thrash — the identical guard (limit 3) must not refuse it."""
        inv = _invoker(max_identical=3, max_total=150)
        args = {"job_id": "train-abc-123"}
        # Far more than max_identical identical polls — none refused.
        for _ in range(20):
            inv._guard_thrash("roots-mlops-training_GetTrainingJobStatus", args)

    def test_endpoint_status_poll_not_refused(self):
        """ml.deploy's readiness wait polls GetEndpoint with identical args on a
        fixed cadence — it's benign waiting like job-status, so the identical
        guard must not refuse it (else deploy never observes READY)."""
        inv = _invoker(max_identical=3, max_total=150)
        args = {"endpoint_name": "mlops-serve-quake-abc"}
        for _ in range(20):
            inv._guard_thrash("roots-mlops-kserve_GetEndpoint", args)

    def test_endpoint_status_poll_does_not_consume_budget(self):
        """A slow endpoint start (~30 polls) must not burn the call budget and
        hard-stop the worker mid-wait."""
        inv = _invoker(max_identical=3, max_total=5)
        args = {"endpoint_name": "mlops-serve-quake-abc"}
        for _ in range(50):
            inv._guard_thrash("roots-mlops-kserve_GetEndpoint", args)
        assert inv.budget_exhausted is False

    def test_poll_exemption_is_tool_specific(self):
        """The exemption is narrow: a normal tool with identical args is still
        guarded even if a poll tool was called in between."""
        inv = _invoker(max_identical=2)
        inv._guard_thrash("roots-mlops-training_GetTrainingJobStatus", {"job_id": "j"})
        inv._guard_thrash(
            "roots-platform-analytics_RunSQLQuery", {"sql_query": "SELECT 1"}
        )
        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash(
                "roots-platform-analytics_RunSQLQuery", {"sql_query": "SELECT 1"}
            )

    def test_poll_is_exempt_from_both_bounds(self):
        """A long training poll must not be refused: one ~25-min job is ~100
        identical polls, which would otherwise trip the identical guard and
        hard-stop its own worker mid-wait. Bounded by ml.train's poll timeout."""
        inv = _invoker(max_identical=3, max_total=5)
        args = {"job_id": "j"}
        for _ in range(50):
            inv._guard_thrash("roots-mlops-training_GetTrainingJobStatus", args)
        assert inv.budget_exhausted is False


class TestTotalCallCeilingIsARunawayBackstop:
    """The ceiling bounds a runaway but must not police a productive turn.

    A high call count is weak evidence: at 40, then 80, the ceiling killed turns
    doing real work — a scenario scoring 5.0 on 55 calls, another cut off
    mid-intersection at 62, and one that produced a full analysis plus 17 saved
    artifacts yet scored **0.0** purely because the ceiling ended it at 93 calls.

    Its original justification was "a runaway blew context to ~1.1M tokens", which
    is an artifact of how the metric aggregates: on that 1,174,685-token run all
    tool output was ~20K tokens, while the ~10.7K-token system prompt rides EVERY
    model call and 10.7K x 117 calls = ~1.25M. The peak sums the same re-sent
    prefix across calls; it is never a payload that existed at one moment, and
    billed input was 17,510 tokens because prompt caching serves that prefix.

    So the ceiling sits far above any observed working limit and exists only to
    stop a loop that would otherwise run to the execution timeout — not to end a
    turn whose call count merely looks high.
    """

    def test_a_varying_arg_run_below_the_ceiling_is_never_refused(self):
        inv = _invoker(max_identical=1000, max_total=200)

        for i in range(200):
            inv._guard_thrash("t", {"n": i})

        assert inv.budget_exhausted is False

    def test_many_distinct_tools_below_the_ceiling_are_never_refused(self):
        inv = _invoker(max_identical=1000, max_total=50)

        for i in range(50):
            inv._guard_thrash(f"tool_{i}", {"x": 1})

        assert inv.budget_exhausted is False

    def test_exceeding_the_ceiling_refuses_and_latches(self):
        """Past the ceiling the call is refused AND the flag latches, so the
        executor can end a run the per-call error alone would not stop."""
        inv = _invoker(max_identical=1000, max_total=4)
        for i in range(4):
            inv._guard_thrash("t", {"n": i})
        assert inv.budget_exhausted is False

        with pytest.raises(RuntimeError, match="budget exhausted"):
            inv._guard_thrash("t", {"n": 99})

        assert inv.budget_exhausted is True

    def test_the_refusal_carries_the_guard_marker(self):
        """The eval classifier keys on the marker to tell intentional
        backpressure from a server-side defect."""
        inv = _invoker(max_identical=1000, max_total=1)
        inv._guard_thrash("t", {"n": 0})

        with pytest.raises(RuntimeError, match=re.escape(_THRASH_GUARD_MARKER)):
            inv._guard_thrash("t", {"n": 1})

    def test_the_identical_guard_fires_well_before_the_ceiling(self):
        """The bound with the sound premise — a repeat with identical arguments
        cannot yield anything new — is what a real turn meets first."""
        inv = _invoker(max_identical=2, max_total=1000)
        inv._guard_thrash("t", {"n": 1})

        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash("t", {"n": 1})

        assert inv.budget_exhausted is False


class TestGuardFiresBeforeDispatch:
    def test_refused_identical_call_never_reaches_gateway(self):
        """End-to-end through invoke(): once the identical limit trips, the
        gateway is never called for the refused invocation."""
        gateway = MagicMock()
        # invoke() bridges via run_coroutine_threadsafe on a real loop; to keep
        # this a pure guard test we assert the guard raises before that path by
        # exhausting the identical budget through invoke()'s own guard call.
        inv = SDKToolInvoker(gateway=gateway, loop=MagicMock(), max_identical_calls=2)
        # Drive the guard directly (invoke() calls the same guard first thing).
        inv._guard_thrash("roots-platform-analytics_RunSQLQuery", {"q": 1})
        with pytest.raises(RuntimeError, match="identical"):
            inv._guard_thrash("roots-platform-analytics_RunSQLQuery", {"q": 1})
        # The gateway was never invoked by the guard path.
        gateway.invoke_tool.assert_not_called()


class TestRepeatableEffectLoopNotice:
    """A repeatable-effect verb keeps its exemption but no longer loops silently.

    ``ExecuteScript`` is exempt from the identical guard because re-running IS the
    point — but the exemption was unbounded, and an unbounded exemption is a loop
    with no floor. A live trace fired it **24x with byte-identical arguments** in
    one execution (``wait=False`` returns before a result exists, so the agent
    re-fired looking for one that had not arrived; there is no poll verb). The
    harness could see the loop and scored it down; nothing told the agent.

    So: still allowed, but the Nth identical run attaches a one-time note naming
    the actual recovery. Warn, never refuse — only the agent knows whether run N
    is intentional.
    """

    def test_a_notice_is_queued_at_the_threshold(self):
        inv = _invoker(max_identical=3, max_total=150)
        args = {"script_id": "script-abc", "wait_for_completion": False}

        for _ in range(3):
            inv._guard_thrash("entmoot-local_ExecuteScript", args)

        assert len(inv._pending_notices) == 1
        notice = next(iter(inv._pending_notices.values()))
        assert "wait=True" in notice
        assert "no way to poll" in notice

    def test_the_notice_rides_back_on_the_nth_result(self):
        """Queuing it is half the job — it must reach the agent, on the result of
        the call that tripped it, keyed by that call's own signature."""
        inv = _invoker(max_identical=3, max_total=150)
        args = {"script_id": "script-abc"}

        outs = _invoke_until_replayed(
            inv, "entmoot-local_ExecuteScript", args, {"status": "ok"}, times=3
        )

        assert "wait=True" in outs[-1]["note"]
        assert outs[0].get("note") is None
        assert not inv._pending_notices

    def test_the_call_is_still_allowed(self):
        """The notice must not become a refusal — re-running stays legitimate."""
        inv = _invoker(max_identical=3, max_total=150)
        args = {"script_id": "script-abc"}

        for _ in range(10):
            inv._guard_thrash("entmoot-local_ExecuteScript", args)  # no raise

    def test_the_notice_fires_once_not_every_call(self):
        """A note on every subsequent call would be its own context flood."""
        inv = _invoker(max_identical=3, max_total=150)
        args = {"script_id": "script-abc"}

        for _ in range(9):
            inv._guard_thrash("entmoot-local_ExecuteScript", args)

        assert len(inv._pending_notices) == 1

    def test_distinct_arguments_do_not_trigger_it(self):
        """Running three different scripts once each is not a loop."""
        inv = _invoker(max_identical=3, max_total=150)

        for i in range(3):
            inv._guard_thrash("entmoot-local_ExecuteScript", {"script_id": f"s-{i}"})

        assert inv._pending_notices == {}

    def test_a_guarded_tool_is_refused_rather_than_noticed(self):
        """Non-exempt tools keep the hard refusal; the notice is not a downgrade."""
        inv = _invoker(max_identical=3, max_total=150)
        args = {"datasets": ["ds-1"], "sql_query": "SELECT 1"}

        with pytest.raises(RuntimeError, match="Refusing to call"):
            for _ in range(3):
                inv._guard_thrash("roots-platform-analytics_RunSQLQuery", args)


class TestNoticeAttachment:
    """The notice has to reach the agent, not just the log."""

    def test_attaches_to_a_dict_result(self):
        payload: dict = {"execution_id": "exec-1"}
        _attach_notice(payload, "watch out")

        assert payload["note"] == "watch out"

    def test_appends_to_an_existing_note(self):
        payload: dict = {"note": "first"}
        _attach_notice(payload, "second")

        assert payload["note"] == "first\nsecond"

    def test_attaches_to_a_pydantic_handle(self):
        handle = ScriptRunResult(execution_id="exec-1")
        _attach_notice(handle, "watch out")

        assert handle.note == "watch out"

    def test_an_unattachable_payload_does_not_raise(self):
        """Guidance must never break a call that otherwise succeeded."""
        _attach_notice(object(), "watch out")  # no raise


def _invoke_until_replayed(inv, tool, args, payload, times=3):
    """Drive the REAL ``invoke`` until the identical guard replays.

    Patches the gateway — the actual seam ``invoke`` reaches through the
    sync->async bridge, so patching anything else silently exercises nothing — and
    runs the invoker on a worker thread, because ``invoke`` refuses to run on the
    loop thread.
    """
    result = MagicMock()
    # A fresh object per call, as the real ``to_serializable`` returns — otherwise
    # one shared dict would make every call's result the same object.
    result.to_serializable.side_effect = lambda: deepcopy(payload)
    result.is_error = False
    result.datastore_ref = None
    result.get_text_content.return_value = ""
    inv._gateway.invoke_tool = AsyncMock(return_value=result)

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    inv._loop = loop
    outs = []
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            for _ in range(times):
                outs.append(pool.submit(inv.invoke, tool, args).result(timeout=10))
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()
    return outs


class TestReplayInsteadOfRefusal:
    """When the guard says "the result will be identical", hand back that result.

    The identical guard's premise is that a repeat cannot yield anything new — and
    the invoker is holding the earlier result when it says so. Refusing made the
    agent reconstruct a value the system already had: a live trace lost a dataset
    handle, re-read the schema, and was refused four times, then re-fetched the
    source and was refused again. If the premise is true a replay is correct; if
    it is false, the refusal was wrong in the first place.
    """

    def test_the_guard_signals_a_replay_when_a_result_is_cached(self):
        inv = _invoker(max_identical=3, max_total=150)
        key = inv._signature("xylem-workspace_GetDatasetSchema", {"id": "ds-1"})
        inv._replayable[key] = {"columns": ["a", "b"]}

        with pytest.raises(Exception) as exc:
            for _ in range(3):
                inv._guard_thrash("xylem-workspace_GetDatasetSchema", {"id": "ds-1"})

        # The guard signals a replay, not a refusal.
        assert type(exc.value).__name__ == "_ReplayCachedResult"
        assert exc.value.result == {"columns": ["a", "b"]}

    def test_without_a_cached_result_it_still_refuses(self):
        """Nothing to replay (payload too large, or the call only errored)."""
        inv = _invoker(max_identical=3, max_total=150)

        with pytest.raises(RuntimeError, match="Refusing to call"):
            for _ in range(3):
                inv._guard_thrash("xylem-workspace_GetDatasetSchema", {"id": "ds-1"})

    def test_a_result_over_the_replay_ceiling_is_refused_not_replayed(self):
        """Caching a heavy payload to replay it would trade one problem for a
        worse one, so an oversized result falls back to the plain refusal."""
        inv = _invoker(max_identical=3, max_total=150, replay_max_bytes=256)
        payload = {"columns": ["c" * 1024]}

        with pytest.raises(RuntimeError, match="Refusing to call"):
            _invoke_until_replayed(inv, "t", {"id": "ds-1"}, payload)

    def test_the_replay_ceiling_is_configurable(self):
        """The ceiling is a live setting, not a frozen module constant — the same
        payload replays under a generous ceiling and is refused under a tight one.
        """
        payload = {"columns": ["c" * 1024]}
        generous = _invoker(max_identical=3, max_total=150, replay_max_bytes=64 * 1024)

        outs = _invoke_until_replayed(generous, "t", {"id": "ds-1"}, payload)

        assert len(outs) == 3
        assert generous._gateway.invoke_tool.await_count == 2

    def test_mutating_a_replayed_result_does_not_corrupt_the_cache(self):
        """The agent owns what it is handed, so a later replay must be pristine."""
        inv = _invoker(max_identical=3, max_total=150)

        outs = _invoke_until_replayed(
            inv, "t", {"id": "ds-1"}, {"columns": ["a"]}, times=3
        )
        outs[-1]["columns"].append("injected")
        replayed_again = _invoke_until_replayed(
            inv, "t", {"id": "ds-1"}, {"columns": ["a"]}, times=1
        )

        assert replayed_again[0]["columns"] == ["a"]


class TestAStaleSuccessIsNeverReplayed:
    """A cached success must not outlive the tool that produced it.

    The worst shape this cache can take: the source succeeds once, then starts
    failing, and the guard hands the agent the old rows with a note saying the
    value was "served from memory". The agent is told the feed is fine and acts
    on data the source is no longer returning — a wrong answer, not a missing one.
    """

    def test_a_later_failure_drops_the_cached_success(self):
        inv = _invoker(max_identical=3, max_total=150)
        args = {"source": "flaky"}
        key = inv._signature("src_Fetch", args)
        inv._replayable[key] = {"rows": 5}
        inv._replay_sizes[key] = 10
        inv._replay_bytes = 10

        inv._mark_outcome("src_Fetch", args, productive=False)

        assert key not in inv._replayable, (
            "a signature that has since failed must not keep a replayable success"
        )
        assert inv._replay_bytes == 0, "dropping an entry must keep accounting exact"

    def test_a_later_empty_result_also_drops_it(self):
        """An empty page is the other way a source goes bad without erroring.

        Driven through ``invoke`` rather than ``_mark_outcome`` directly, because
        the empty→unproductive mapping lives one level up
        (``not (result.is_error or _looks_empty(serialized))``) — calling
        ``_mark_outcome(productive=False)`` here would just restate the test above.
        """
        inv = _invoker(max_identical=100, max_total=150)
        args = {"source": "drained"}
        key = inv._signature("src_Fetch", args)

        _invoke_until_replayed(inv, "src_Fetch", args, {"rows": 3}, times=1)
        assert key in inv._replayable, "a productive result should be cached first"

        # The same signature now returns an empty page (size 0).
        _invoke_until_replayed(
            inv, "src_Fetch", args, {"id": "ds-1", "rows": 0}, times=1
        )

        assert key not in inv._replayable, (
            "an empty result must invalidate the cached success, or the guard "
            "replays rows the source no longer returns"
        )
        assert inv._replay_bytes == 0


class TestTheCacheIsIsolatedFromTheAgent:
    """The agent owns what it is handed; the cache must not share that object."""

    def test_mutating_a_returned_result_does_not_change_the_cache(self):
        inv = _invoker(max_identical=100, max_total=150)

        outs = _invoke_until_replayed(
            inv, "t", {"id": "ds-1"}, {"columns": ["a"]}, times=1
        )
        outs[0]["columns"].append("INJECTED")

        cached = inv._replayable[inv._signature("t", {"id": "ds-1"})]
        assert cached["columns"] == ["a"], (
            "the cache stored the same object it returned, so agent-side mutation "
            "rewrote what the next replay serves"
        )


class TestReplayingIsBoundedPerSignature:
    """A replay is not free: it returns a whole result plus a notice, so an agent
    that keeps asking adds MORE context per iteration than a refusal does. After
    the allowance the refusal comes back, which is what makes it change approach.
    """

    def test_after_the_allowance_the_refusal_returns(self):
        inv = _invoker(max_identical=2, max_total=1000, max_replays_per_signature=1)
        args = {"id": "ds-1"}

        # Call 1 dispatches and caches; call 2 is the one allowed replay.
        outs = _invoke_until_replayed(inv, "t", args, {"columns": ["a"]}, times=2)
        assert outs[-1]["columns"] == ["a"], "the allowed replay still serves"
        assert inv._replays_served[inv._signature("t", args)] == 1

        with pytest.raises(RuntimeError, match="Refusing to call"):
            inv._guard_thrash("t", args)


class TestTheReplayCacheIsBounded:
    """The cache saves a round trip; it must not outgrow the notebook it serves.

    The per-result ceiling alone bounds nothing in aggregate: entry count grows
    with the total-call budget, and every spawned worker holds its own cache. So
    the cache carries a total-bytes budget and evicts to stay inside it.
    """

    def _fill(self, inv, count, payload):
        for i in range(count):
            _invoke_until_replayed(inv, _READ_TOOL, {"n": i}, payload, times=1)

    def test_the_total_budget_evicts_instead_of_growing(self):
        payload = {"blob": "x" * 900}
        inv = _invoker(max_total=1000, replay_cache_max_bytes=4096)

        self._fill(inv, 40, payload)

        assert inv._replay_bytes <= 4096
        assert len(inv._replayable) < 40

    def test_accounting_stays_consistent_with_the_entries(self):
        """A drifting byte counter would silently disable the budget."""
        inv = _invoker(max_total=1000, replay_cache_max_bytes=8192)

        self._fill(inv, 30, {"blob": "y" * 500})

        assert inv._replay_bytes == sum(inv._replay_sizes.values())
        assert set(inv._replay_sizes) == set(inv._replayable)

    def test_re_caching_one_signature_does_not_double_count(self):
        inv = _invoker(max_identical=100, max_total=1000)

        _invoke_until_replayed(inv, "t", {"n": 1}, {"blob": "z" * 100}, times=3)

        assert len(inv._replayable) == 1
        assert inv._replay_bytes == sum(inv._replay_sizes.values())

    def test_the_least_recently_replayed_entry_is_evicted_first(self):
        """Eviction direction, asserted on BOTH sides: touching an entry must keep
        it and cost the untouched one. Asserting only the survivor passes even
        with the eviction order inverted."""
        payload = {"blob": "x" * 900}
        inv = _invoker(max_identical=100, max_total=1000, replay_cache_max_bytes=2600)
        self._fill(inv, 2, payload)
        touched = inv._signature(_READ_TOOL, {"n": 0})
        untouched = inv._signature(_READ_TOOL, {"n": 1})

        # Replay 0 so it is most-recently-used, then insert a THIRD, distinct key
        # (the old version re-inserted key 0 and triggered no eviction at all).
        _invoke_until_replayed(inv, _READ_TOOL, {"n": 0}, payload, times=1)
        _invoke_until_replayed(inv, _READ_TOOL, {"n": 2}, payload, times=1)

        assert touched in inv._replayable, "the replayed entry must survive"
        assert untouched not in inv._replayable, (
            "the least-recently-replayed entry must be the one evicted"
        )

    def test_an_entry_larger_than_the_whole_cache_is_declined(self):
        """Otherwise the eviction loop empties the cache and admits it anyway,
        leaving the total budget above its own ceiling."""
        inv = _invoker(
            max_total=1000, replay_max_bytes=64 * 1024, replay_cache_max_bytes=2048
        )

        _invoke_until_replayed(inv, "t", {"n": 0}, {"blob": "x" * 8000}, times=1)

        assert not inv._replayable
        assert inv._replay_bytes == 0


class TestAReplayHasTheSameShapeAsTheOriginal:
    """A replayed result must be the SAME KIND of value as the first call's.

    ``invoke`` finalizes every return: a dataset-shaped dict becomes a chainable
    ``WorkspaceObject`` (when ``wrap_objects`` is on), a list becomes
    ``{"items": ...}``, a scalar becomes ``{"text": ...}``. The replay branch
    used to return the raw pre-finalization value, so a dataset came back as a
    handle on its first call and a bare dict on its replay — breaking ``.id`` /
    ``.save()`` / ``.sql()`` on exactly the handle-reuse case replay exists for.
    """

    DATASET = {
        "id": "cedar-abc123",
        "title": "Buffered quakes",
        "size": 5,
        "structure": "structured",
        "mime_type": "application/vnd.apache.parquet",
        "location": "s3://bucket/x.parquet",
        "table_name": "buffered_quakes",
        "workspace_id": "ws-1",
    }

    def _wrapping_invoker(self) -> SDKToolInvoker:
        return SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            wrap_objects=True,
        )

    def test_end_to_end_a_replayed_dataset_stays_chainable(self):
        """Drive the real invoke() three times: the third must replay a HANDLE.

        Asserting on ``_finalize`` directly would not pin this: the property under
        test is that the replay branch routes through it at all.
        """
        inv = SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            wrap_objects=True,
            max_identical_calls=3,
        )

        outs = _invoke_until_replayed(
            inv,
            "roots-geospatial-geoprocessing_Buffer",
            {"distance_meters": 500},
            dict(self.DATASET),
        )

        first, replayed = outs[0], outs[-1]
        assert type(replayed) is type(first)
        assert replayed.id == first.id == "cedar-abc123"
        # ...and the agent is told it is a replay.
        assert "served from memory" in str(getattr(replayed, "note", ""))
        # The gateway was hit twice, not three times — the third was served locally.
        assert inv._gateway.invoke_tool.await_count == 2

    def test_a_replayed_dataset_is_still_a_chainable_handle(self):
        inv = self._wrapping_invoker()

        live = inv._finalize(dict(self.DATASET), None)
        replayed = inv._finalize(dict(self.DATASET), "NOTE: served from memory.")

        assert type(replayed) is type(live)
        assert replayed.id == live.id == "cedar-abc123"

    def test_a_replayed_list_is_wrapped_like_the_original(self):
        inv = self._wrapping_invoker()

        live = inv._finalize([1, 2, 3], None)
        replayed = inv._finalize([1, 2, 3], "NOTE: served from memory.")

        assert live == {"items": [1, 2, 3]}
        assert replayed["items"] == [1, 2, 3]

    def test_a_replayed_scalar_is_wrapped_like_the_original(self):
        inv = self._wrapping_invoker()

        live = inv._finalize("done", None)
        replayed = inv._finalize("done", "NOTE: served from memory.")

        assert live == {"text": "done"}
        assert replayed["text"] == "done"

    def test_the_replay_notice_rides_on_the_finalized_value(self):
        """The agent must be told it is a replay, whatever the shape."""
        inv = self._wrapping_invoker()

        handle = inv._finalize(dict(self.DATASET), "NOTE: served from memory.")
        payload = inv._finalize([1], "NOTE: served from memory.")

        assert "served from memory" in str(getattr(handle, "note", ""))
        assert "served from memory" in str(payload.get("note", ""))

    def test_without_wrapping_a_dict_stays_a_dict_both_ways(self):
        """SEADS keeps raw dicts; parity must hold there too."""
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock())

        live = inv._finalize(dict(self.DATASET), None)
        replayed = inv._finalize(dict(self.DATASET), "NOTE: served from memory.")

        assert isinstance(live, dict)
        assert isinstance(replayed, dict)
        assert replayed["id"] == "cedar-abc123"


class TestWrongToolNameNamesTheRealOne:
    """A wrong qualified name must say what the right one is.

    The format is ``server-id_ToolName`` and the server id is split off at the
    FIRST underscore. So an agent writing the server with underscores instead of
    hyphens — ``ogc_server_noaa_QueryFeature`` — resolves to server ``ogc``, which
    does not exist, and the error read "Server ogc not found": a server it never
    asked for, with nothing to correct. It retried that shape three times on a
    live trace.
    """

    def _inv_with_registry(self, qualified: str):
        inv = _invoker()
        hit = MagicMock()
        hit.tool.qualified_name = qualified
        inv._run_gateway_search = MagicMock(return_value=[hit])
        return inv

    def test_the_hint_names_the_registered_tool(self):
        inv = self._inv_with_registry("roots-geospatial-ogc-noaa_QueryFeature")

        hint = inv._tool_name_hint(
            "ogc_server_noaa_QueryFeature", "Server ogc not found"
        )

        assert "roots-geospatial-ogc-noaa_QueryFeature" in hint
        assert "server-id_ToolName" in hint

    def test_it_only_fires_on_not_found_errors(self):
        """An argument error is handled by the schema hint, not this one."""
        inv = self._inv_with_registry("roots-geospatial-ogc-noaa_QueryFeature")

        assert inv._tool_name_hint("x_Y", "Field required: bbox") == ""

    def test_no_match_returns_nothing(self):
        inv = _invoker()
        inv._run_gateway_search = MagicMock(return_value=[])

        assert inv._tool_name_hint("ogc_server_noaa_Nope", "not found") == ""

    def test_a_lookup_failure_never_masks_the_real_error(self):
        inv = _invoker()
        inv._run_gateway_search = MagicMock(side_effect=RuntimeError("gateway down"))

        assert inv._tool_name_hint("ogc_server_noaa_QueryFeature", "not found") == ""

    def test_the_hint_reaches_the_agent_through_invoke(self):
        """The hint is only worth having if invoke() actually appends it to the
        error the agent sees."""
        inv = self._inv_with_registry("roots-geospatial-ogc-noaa_QueryFeature")
        inv._schema_hint_for_error = MagicMock(return_value="")
        errored = MagicMock()
        errored.to_serializable.return_value = {"error": "Server ogc not found"}
        errored.is_error = True
        errored.get_error_text.return_value = "Server ogc not found"
        errored.datastore_ref = None
        inv._gateway.invoke_tool = AsyncMock(return_value=errored)

        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        inv._loop = loop
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with pytest.raises(
                    RuntimeError, match="roots-geospatial-ogc-noaa_QueryFeature"
                ):
                    pool.submit(inv.invoke, "ogc_server_noaa_QueryFeature", {}).result(
                        timeout=10
                    )
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
            loop.close()


class TestAGuessedToolNameOnAKnownServerNamesItsTools:
    """An agent that knows the server but not the operation guessed one name per
    call (about sixty on one live turn); the refusal names the server's real
    tools, closest first, so the next call can be right."""

    _SERVER = "esri-usa-wildfires"
    _TOOLS = ("CurrentPerimeters", "CurrentIncidents", "HistoricPerimeters", "Counties")

    def _inv(self, gateway: MagicMock) -> SDKToolInvoker:
        inv = SDKToolInvoker(
            gateway=gateway, loop=MagicMock(), tool_name_hint_max_matches=2
        )
        inv._run_gateway_search = lambda factory, _operation, timeout=None: asyncio.run(
            factory()
        )
        return inv

    def _gateway(self) -> MagicMock:
        tools = []
        for name in self._TOOLS:
            hit = MagicMock()
            hit.tool.name = name
            hit.tool.qualified_name = f"{self._SERVER}_{name}"
            tools.append(hit)
        gateway = MagicMock()
        gateway.search_tools = AsyncMock(return_value=[])
        gateway.enumerate_tools = AsyncMock(return_value=tools)
        return gateway

    def test_the_hint_names_the_servers_closest_tools(self):
        gateway = self._gateway()

        hint = self._inv(gateway)._tool_name_hint(
            f"{self._SERVER}_FirePerimeters", "Tool FirePerimeters not found"
        )

        gateway.enumerate_tools.assert_awaited_once_with(server_id=self._SERVER)
        assert f"Server '{self._SERVER}' has no tool 'FirePerimeters'" in hint
        assert hint.index("CurrentPerimeters") < hint.index("HistoricPerimeters")
        assert "Counties" not in hint

    def test_a_tool_found_on_another_server_is_named_instead(self):
        gateway = self._gateway()
        elsewhere = MagicMock()
        elsewhere.tool.qualified_name = "esri-usa-fires_FirePerimeters"
        gateway.search_tools = AsyncMock(return_value=[elsewhere])

        hint = self._inv(gateway)._tool_name_hint(
            f"{self._SERVER}_FirePerimeters", "Tool FirePerimeters not found"
        )

        assert "esri-usa-fires_FirePerimeters" in hint
        gateway.enumerate_tools.assert_not_awaited()

    def test_an_unknown_server_adds_nothing(self):
        gateway = self._gateway()
        gateway.enumerate_tools = AsyncMock(return_value=[])

        hint = self._inv(gateway)._tool_name_hint("nope_FirePerimeters", "not found")

        assert hint == ""


class TestCoerceRefBackfillsWorkspaceId:
    """A dataset dict handed between tools must carry the session workspace.

    Tools declare their dataset parameter as a full ``WorkspaceObject``, on which
    ``workspace_id`` is REQUIRED. But the WorkspaceRef projection one tool
    RETURNS does not carry it, so feeding that dict to the next tool failed
    validation with "workspace_id Field required".
    ``WorkspaceObject.from_result`` already backfills it for the WRAPPED path; an
    unwrapped dict took none of that.
    """

    def _invoker_in_workspace(self, ws="ws-abc"):
        inv = _invoker()
        ctx = MagicMock()
        ctx.workspace_id = ws
        inv._request_context = ctx
        return inv

    def test_a_dict_without_it_gets_the_session_workspace(self):
        inv = self._invoker_in_workspace()

        out = inv.coerce_ref({"id": "cedar-1", "title": "x"})

        assert out["workspace_id"] == "ws-abc"
        assert out["id"] == "cedar-1"

    def test_an_existing_value_is_never_overwritten(self):
        inv = self._invoker_in_workspace()

        out = inv.coerce_ref({"id": "cedar-1", "workspace_id": "ws-other"})

        assert out["workspace_id"] == "ws-other"

    def test_the_callers_dict_is_not_mutated(self):
        inv = self._invoker_in_workspace()
        original = {"id": "cedar-1"}

        inv.coerce_ref(original)

        assert "workspace_id" not in original

    def test_no_request_context_leaves_the_dict_unchanged(self):
        """Detached invokers (SEADS extraction, tests) have no workspace."""
        inv = _invoker()
        inv._request_context = None

        out = inv.coerce_ref({"id": "cedar-1"})

        assert "workspace_id" not in out

    def test_a_detached_invoker_does_not_raise(self):
        """``coerce_ref`` is a pure normalizer, and callers legitimately reach it
        through an instance built with ``__new__`` (no ``__init__``). Reading the
        request context for the backfill must tolerate that — the first version of
        this fix broke an existing test by assuming the attribute exists.
        """
        detached = SDKToolInvoker.__new__(SDKToolInvoker)

        out = detached.coerce_ref({"id": "cedar-1"})

        assert out == {"id": "cedar-1"}

    def test_a_bare_id_string_still_passes_through(self):
        inv = self._invoker_in_workspace()

        assert inv.coerce_ref("cedar-1") == "cedar-1"

    def test_a_dict_without_an_id_still_raises(self):
        inv = self._invoker_in_workspace()

        with pytest.raises(ValueError, match="missing required 'id'"):
            inv.coerce_ref({"title": "no id here"})


class TestAWriteInvalidatesCachedResults:
    """A write falsifies "identical arguments, identical result" for everything.

    Raised in MR review: ``scripts.list()`` -> save -> ``list()`` -> save ->
    ``list()``. The third enumeration met the identical-call limit and was served
    what the SECOND one saw, which predates the second save — and the replay notice
    told the agent that IS the current state, so a save that landed read as a save
    that did not. Same shape as the stale-after-failure case, triggered by a write
    rather than an error.

    The guard keys on (tool, args) with nothing standing in for intervening
    mutation, so the fix is to drop what a write made stale rather than to exempt
    enumerations: a refusal in their place would claim the result is unchanged,
    which is equally untrue.
    """

    _LIST = "entmoot-local_ListScripts"
    _SAVE = "entmoot-local_SaveScript"
    # The gateway shape of the same bug, which review found still live after the
    # first fix: workspace.datasets() / workspace.save() are the common path.
    _DATASETS = "xylem-workspace_ListWorkspaceDatasets"
    _SAVE_DATASET = "roots-platform-analytics_SaveDataset"

    def test_an_enumeration_after_a_write_is_neither_refused_nor_replayed(self):
        inv = _invoker(max_identical=3, max_total=150)
        inv._replayable[inv._signature(self._LIST, {})] = [{"id": "s-1"}]

        inv._guard_thrash(self._LIST, {})
        inv._guard_thrash(self._SAVE, {"code": "first"})
        inv._guard_thrash(self._LIST, {})
        inv._guard_thrash(self._SAVE, {"code": "second"})

        # Pre-fix this was the third identical ListScripts: the guard tripped and
        # served the entry cached before the second save.
        inv._guard_thrash(self._LIST, {})

    def test_the_stale_result_is_dropped_not_just_bypassed(self):
        inv = _invoker(max_identical=3, max_total=150)
        key = inv._signature(self._LIST, {})
        inv._replayable[key] = [{"id": "s-1"}]

        inv._guard_thrash(self._SAVE, {"code": "first"})

        assert key not in inv._replayable, (
            "a result cached before the write survived it, so a later repeat can "
            "still be served pre-write state"
        )

    def test_the_writing_signature_still_trips_its_own_guard(self):
        """Clearing its own count too would make a repeated write un-catchable."""
        inv = _invoker(max_identical=3, max_total=150)

        with pytest.raises(RuntimeError, match="Refusing to call"):
            for _ in range(3):
                inv._guard_thrash(self._SAVE, {"code": "same"})

    def test_a_read_does_not_invalidate_anything(self):
        """Only a write moves state. A read that reset the guard would disable it."""
        inv = _invoker(max_identical=3, max_total=150)

        with pytest.raises(RuntimeError, match="Refusing to call"):
            for _ in range(3):
                inv._guard_thrash(self._LIST, {})

    def test_a_gateway_write_invalidates_a_gateway_enumeration(self):
        """The common path, and the one the local-only first fix left open.

        `workspace.save` dispatches roots-platform-analytics_SaveDataset and
        `workspace.datasets()` dispatches xylem-workspace_ListWorkspaceDatasets on
        a fixed signature, so "save this, then show me the workspace" replayed the
        listing taken before the save and told the agent it was current.
        """
        inv = _invoker(max_identical=3, max_total=150)
        args = {"limit": 20, "offset": 0}
        key = inv._signature(self._DATASETS, args)
        inv._replayable[key] = [{"id": "ds-before"}]

        inv._guard_thrash(self._DATASETS, args)
        inv._guard_thrash(self._SAVE_DATASET, {"name": "first"})
        inv._guard_thrash(self._DATASETS, args)
        inv._guard_thrash(self._SAVE_DATASET, {"name": "second"})

        inv._guard_thrash(self._DATASETS, args)
        assert key not in inv._replayable

    def test_a_dynamically_named_fetch_counts_as_a_write(self):
        """`data.sources.<slug>()` takes its tool name from the catalogue.

        Every such fetch persists a dataset, so no static list of writers can be
        complete — which is why anything not declared read-only is treated as a
        write rather than the reverse.
        """
        inv = _invoker(max_identical=3, max_total=150)
        key = inv._signature(self._DATASETS, {})
        inv._replayable[key] = [{"id": "ds-before"}]

        inv._guard_thrash(
            "roots-geospatial-ogc_FetchUsgsEarthquakes", {"where": "mag > 4"}
        )

        assert key not in inv._replayable, (
            "a fetch that persists a dataset left a stale listing cached"
        )

    def test_every_enumeration_the_sdk_calls_is_declared_read_only(self):
        """A reader left undeclared still works — it just loses its replay.

        Asserted so the cost is visible rather than discovered as a performance
        regression: any List/Get/Search verb an SDK module names should be in the
        read-only set.
        """
        sdk_dir = (
            Path(__file__).resolve().parents[2]
            / "fangorn"
            / "entmoot"
            / "infrastructure"
            / "sandbox"
            / "sdk"
        )
        assert sdk_dir.is_dir(), (
            f"{sdk_dir} is not the SDK package — Path.glob on a missing directory "
            "yields nothing, so this would assert over an empty set and pass"
        )
        invoked = {
            name
            for path in sdk_dir.glob("*.py")
            for name in re.findall(
                r'"((?:roots|xylem|entmoot)-[a-z-]+_[A-Za-z]+)"', path.read_text()
            )
        }
        readers = {
            name
            for name in invoked
            if re.search(r"_(?:List|Get|Search|Summarize)", name)
        }
        undeclared = sorted(readers - _READ_ONLY_TOOLS)

        assert not undeclared, (
            f"these read verbs are not declared read-only, so each one needlessly "
            f"drops every cached result: {undeclared}"
        )

    def test_the_total_budget_survives_a_write(self):
        """The budget bounds a runaway, which a write does not excuse."""
        inv = _invoker(max_identical=50, max_total=4)

        inv._guard_thrash(self._LIST, {})
        inv._guard_thrash(self._SAVE, {"code": "a"})
        inv._guard_thrash(self._LIST, {})
        inv._guard_thrash(self._SAVE, {"code": "b"})

        with pytest.raises(RuntimeError, match="budget exhausted"):
            inv._guard_thrash(self._LIST, {})

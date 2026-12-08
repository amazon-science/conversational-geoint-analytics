"""Notices attached to results are rendered where the agent reads them."""

from __future__ import annotations

import pandas as pd
import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.inline_rows import frame_inline_result
from fangorn.entmoot.infrastructure.sandbox.sdk.notices import (
    collect_notices,
    notice_suffix,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.results import (
    ScheduleResult,
    ScriptRunResult,
)


class TestCollectNotices:
    def test_dict_and_model_extras_are_read(self):
        assert collect_notices({"note": "replayed"}) == ["replayed"]
        result = ScheduleResult(id="s1", note="replayed")
        assert collect_notices(result) == ["replayed"]

    def test_falsy_values_are_ignored(self):
        assert collect_notices({"note": "", "warnings": [], "truncated": False}) == []
        assert notice_suffix({"note": ""}) == ""

    def test_list_warnings_one_line_each(self):
        assert collect_notices({"warnings": ["a", "b"]}) == [
            "warnings: a",
            "warnings: b",
        ]


class TestResultReprs:
    def test_replayed_note_is_on_the_second_line(self):
        result = ScheduleResult(
            id="s1", schedule_enabled=True, note="Identical call; returned from memory."
        )
        lines = repr(result).splitlines()
        assert len(lines) == 2
        assert "returned from memory" in lines[1]
        assert str(result) == repr(result)

    def test_no_note_keeps_single_line(self):
        assert "\n" not in repr(ScheduleResult(id="s1"))

    def test_failed_run_shows_the_final_exception_line(self):
        error = (
            "Script failed: Traceback (most recent call last):\n"
            '  File "<script>", line 3, in <module>\n'
            "KeyError: 'missing'\n"
        )
        run = ScriptRunResult(script_id="sc1", status="failed", error=error)
        assert repr(run) == "<ScriptRun sc1 FAILED: KeyError: 'missing'>"

    def test_failed_run_without_error_text(self):
        run = ScriptRunResult(script_id="sc1", status="failed")
        assert "(no error text)" in repr(run)


class TestSqlFrameAnnouncesNotices:
    def test_note_on_the_handle_is_printed(self, capsys):
        handle = {"id": "ds-1", "size": 1, "data": [{"n": 1}], "note": "replayed"}
        frame = frame_inline_result(handle, too_large_hint="LIMIT it")
        assert isinstance(frame, pd.DataFrame)
        assert "[notice] replayed" in capsys.readouterr().out

    def test_no_note_prints_nothing(self, capsys):
        handle = {"id": "ds-1", "size": 1, "data": [{"n": 1}]}
        frame_inline_result(handle, too_large_hint="LIMIT it")
        assert capsys.readouterr().out == ""

    def test_too_large_still_raises(self):
        with pytest.raises(ValueError):
            frame_inline_result({"id": "ds-1", "size": 9}, too_large_hint="x")

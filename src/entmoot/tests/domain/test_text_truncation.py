"""``truncate_keep_tail`` keeps both ends of long text and says what it dropped."""

from __future__ import annotations

from fangorn.entmoot.domain.text_truncation import truncate_keep_tail


class TestTruncateKeepTail:
    def test_short_text_is_unchanged(self):
        assert truncate_keep_tail("hello", 500) == "hello"

    def test_text_at_the_limit_is_unchanged(self):
        text = "x" * 500
        assert truncate_keep_tail(text, 500) == text

    def test_long_output_keeps_head_tail_and_marker(self):
        text = "START" + "-" * 2000 + "ANSWER=42"
        out = truncate_keep_tail(text, 500)
        assert len(out) <= 500
        assert out.startswith("START")
        assert out.endswith("ANSWER=42")
        assert "[truncated:" in out

    def test_marker_reports_dropped_and_total(self):
        out = truncate_keep_tail("a" * 1000, 300)
        marker = _marker(out)
        dropped, total = (int(p) for p in marker.split() if p.isdigit())
        assert total == 1000
        assert dropped == 1000 - (len(out) - len(f"\n{marker}\n"))

    def test_traceback_keeps_the_final_exception_line(self):
        trace = "Traceback (most recent call last):\n" + '  File "x.py"\n' * 200
        out = truncate_keep_tail(trace + "ValueError: bad input", 300)
        assert out.splitlines()[-1] == "ValueError: bad input"
        assert out.startswith("Traceback")

    def test_limit_smaller_than_marker_still_honours_limit(self):
        out = truncate_keep_tail("a" * 100 + "END", 10)
        assert out == "a" * 7 + "END"
        assert truncate_keep_tail("abc" * 50, 0) == ""


def _marker(text: str) -> str:
    start = text.index("[truncated:")
    return text[start : text.index("]", start) + 1]

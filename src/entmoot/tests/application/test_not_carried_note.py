"""The prompt note naming variables a prior turn could not carry over."""

from fangorn.entmoot.application.executors.chat.prompts_util import not_carried_note


class TestNotCarriedNote:
    def test_empty_when_everything_carried(self):
        assert not_carried_note([]) == ""

    def test_names_the_dropped_variables(self):
        note = not_carried_note(["df", "model"])
        assert "`df`, `model`" in note
        assert "undefined" in note

    def test_long_lists_are_truncated(self):
        note = not_carried_note([f"v{i}" for i in range(25)])
        assert "`v19`" in note and "`v20`" not in note
        assert "and 5 more" in note

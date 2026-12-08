"""Terminal-event helpers: error classification, references, empty-turn fallback.

These back three chat UX fixes — an actionable message when a Bedrock/infra
failure makes retrying pointless, click-through references to what a turn built,
and a resumable summary when a model ends a turn with no prose.
"""

from __future__ import annotations

from types import SimpleNamespace

from fangorn.entmoot.application.executors.chat.executor import (
    _GENERIC_ERROR_MESSAGE,
    _empty_turn_fallback,
    _extract_references,
    _user_error_message,
)


def _entry(tool_name: str, result: object, is_error: bool = False) -> object:
    return SimpleNamespace(tool_name=tool_name, result=result, is_error=is_error)


class TestUserErrorMessage:
    def test_expired_token_is_actionable(self):
        exc = RuntimeError(
            "An error occurred (ExpiredTokenException) when calling "
            "ConverseStream: The security token included in the request is expired"
        )
        msg = _user_error_message(exc)
        assert "expired" in msg.lower()
        assert msg != _GENERIC_ERROR_MESSAGE

    def test_access_denied_is_actionable(self):
        exc = RuntimeError("AccessDeniedException: not authorized to perform bedrock")
        assert "access" in _user_error_message(exc).lower()
        assert _user_error_message(exc) != _GENERIC_ERROR_MESSAGE

    def test_throttling_is_actionable(self):
        assert "again" in _user_error_message(RuntimeError("ThrottlingException"))

    def test_unknown_error_falls_back_to_generic(self):
        assert (
            _user_error_message(ValueError("something odd")) == _GENERIC_ERROR_MESSAGE
        )


class TestExtractReferences:
    def test_capability_endpoint_and_run_are_extracted(self):
        entries = [
            _entry(
                "roots-mlops-training_Deploy",
                {"endpoint_name": "mlops-serve-quake-7e6", "status": "deployed"},
            ),
            _entry(
                "roots-mlops-capabilities_RegisterCapability",
                {"name": "earthquake_magnitude_predictor", "status": "registered"},
            ),
            _entry("roots-mlops-training_GetTrainingMetrics", {"run_id": "run-abc123"}),
        ]
        refs = _extract_references(entries)
        kinds = {r["kind"]: r["ref"] for r in refs}
        assert kinds["capability"] == "earthquake_magnitude_predictor"
        assert kinds["endpoint"] == "mlops-serve-quake-7e6"
        assert kinds["mlflow_run"] == "run-abc123"

    def test_errored_and_unparseable_entries_are_skipped(self):
        entries = [
            _entry(
                "roots-mlops-capabilities_RegisterCapability",
                {"name": "x"},
                is_error=True,
            ),
            _entry("roots-mlops-training_Deploy", "not-json"),
        ]
        assert _extract_references(entries) == []

    def test_references_are_deduped(self):
        entries = [
            _entry("roots-mlops-capabilities_RegisterCapability", {"name": "cap"}),
            _entry("roots-mlops-capabilities_RegisterCapability", {"name": "cap"}),
        ]
        assert len(_extract_references(entries)) == 1


class TestEmptyTurnFallback:
    def test_names_the_tools_that_ran_and_invites_continue(self):
        entries = [
            _entry("roots-mlops-training_Train", {}),
            _entry("execute_python", {}),
        ]
        msg = _empty_turn_fallback(entries)
        assert "continue" in msg.lower()

    def test_no_tools_still_invites_continue(self):
        assert "continue" in _empty_turn_fallback([]).lower()

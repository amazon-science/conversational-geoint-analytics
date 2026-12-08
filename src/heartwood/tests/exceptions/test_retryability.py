"""``is_retryable`` makes a claim only where the code settles it."""

import pytest

from fangorn.heartwood.exceptions import (
    NON_RETRYABLE_ERROR_CODES,
    RETRYABLE_ERROR_CODES,
    ErrorCode,
    is_retryable,
)


class TestIsRetryable:
    def test_sets_do_not_overlap(self):
        assert not RETRYABLE_ERROR_CODES & NON_RETRYABLE_ERROR_CODES

    @pytest.mark.parametrize("code", sorted(RETRYABLE_ERROR_CODES))
    def test_transient_codes_are_retryable(self, code):
        assert is_retryable(code) is True
        assert is_retryable(code.value) is True

    @pytest.mark.parametrize("code", sorted(NON_RETRYABLE_ERROR_CODES))
    def test_explicit_codes_are_not_retryable(self, code):
        assert is_retryable(code) is False

    @pytest.mark.parametrize(
        "code",
        [
            ErrorCode.INVOCATION_ERROR,
            ErrorCode.UNKNOWN,
            ErrorCode.DATA_UNAVAILABLE,
            ErrorCode.CAPABILITY_NOT_READY,
            ErrorCode.CAPABILITY_MODEL_ERROR,
            "NOT_A_CODE",
            None,
            "",
        ],
    )
    def test_catch_all_ambiguous_and_unrecognised_make_no_claim(self, code):
        assert is_retryable(code) is None

"""Errors raised when platform tool controls refuse a tool call."""

from __future__ import annotations

from fangorn.heartwood.exceptions import ErrorCode, FangornError


class ToolRateLimitedError(FangornError):
    """The caller exhausted their platform tool-call allowance for this minute.

    Carries ``ErrorCode.RATE_LIMITED`` so the worker's error classification
    (``WorkerLoop._extract_error_code``) and the error stream report it as the
    transient, retry-later refusal it is rather than an uncoded failure.
    """

    error_code = ErrorCode.RATE_LIMITED

    def __init__(
        self, limit: int, retry_after_s: int, scope: str = "this user"
    ) -> None:
        """Describe the exhausted allowance.

        Args:
            limit: Calls per minute the allowance permits.
            retry_after_s: Seconds until the window resets.
            scope: What the allowance covers: ``this user``, ``server 'x'`` or
                ``tool 'x'``. Names the one to wait out or avoid.
        """
        self.limit = limit
        self.retry_after_s = retry_after_s
        self.scope = scope
        super().__init__(
            f"Tool-call rate limit reached ({limit} calls per minute for {scope}). "
            f"Wait about {retry_after_s}s before calling again, or answer with "
            "what you already have.",
            details={"limit": limit, "retry_after_s": retry_after_s, "scope": scope},
        )


__all__ = ["ToolRateLimitedError"]

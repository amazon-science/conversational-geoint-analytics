"""Retry budget for tests that page through a live, changing feed.

NOAA hazards deletes and appends rows every minute or two, so a paged read can
legitimately stop with ``source_changed``. A test that needs a quiet read retries
only on that signal, never on a failed assertion (unlike ``@pytest.mark.flaky``),
and every attempt still checks that a changed source added nothing. A run that
needed a retry says so in the warnings summary: if those climb while NOAA is no
busier, the change check is firing when nothing changed.
"""

import warnings

__all__ = ["MAX_LIVE_FEED_ATTEMPTS", "LiveFeedRetryWarning", "warn_if_retried"]

MAX_LIVE_FEED_ATTEMPTS = 3


class LiveFeedRetryWarning(UserWarning):
    """A live-feed test needed more than one attempt to get a quiet read."""


def warn_if_retried(attempt: int) -> None:
    """Report a pass that needed more than one attempt.

    Args:
        attempt: The 1-based attempt that passed.
    """
    if attempt > 1:
        warnings.warn(
            f"live feed changed mid-read; passed on attempt {attempt} "
            f"of {MAX_LIVE_FEED_ATTEMPTS}",
            LiveFeedRetryWarning,
            stacklevel=2,
        )

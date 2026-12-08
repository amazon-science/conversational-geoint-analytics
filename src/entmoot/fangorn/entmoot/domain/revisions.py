"""Optimistic concurrency for revisioned admin state.

The LLM policy, skills, context blocks and the base prompt override all take a
new revision on every write and refuse a write based on a stale one.
"""

from __future__ import annotations


class RevisionConflictError(RuntimeError):
    """Raised when an update's expected_revision != the stored revision."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"Expected revision {expected} but store is at {actual}")


__all__ = ["RevisionConflictError"]

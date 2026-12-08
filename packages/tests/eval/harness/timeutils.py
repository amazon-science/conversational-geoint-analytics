"""Timestamp conversion helpers shared across the eval harness.

Kept in one place so the runner (event extraction) and the MLflow logger
(span timing) share a single implementation rather than duplicating it.
"""

from __future__ import annotations

from datetime import datetime, timezone


def iso_to_ns(timestamp: str) -> int | None:
    """Parse an ISO-8601 timestamp to epoch nanoseconds, or None on failure."""
    if not timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return int(parsed.timestamp() * 1_000_000_000)


def ns_to_iso(ns: int) -> str:
    """Format epoch nanoseconds as an ISO-8601 UTC timestamp."""
    return datetime.fromtimestamp(ns / 1_000_000_000, tz=timezone.utc).isoformat()

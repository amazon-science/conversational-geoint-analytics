"""Checkpointing and structured error tracking for long-running experiments."""

from __future__ import annotations

import json
import logging
import traceback
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class Checkpoint:
    """Periodic checkpoint/resume for experiment loops.

    Saves completed trial results to disk. On resume, skips already-completed trials.

    Args:
        path: Checkpoint file path (JSON lines format).
        save_every: Save after this many new trials.
    """

    def __init__(self, path: str | Path, save_every: int = 10):
        self.path = Path(path)
        self.save_every = save_every
        self._results: list[dict] = []
        self._completed_ids: set[int] = set()
        self._unsaved: int = 0

        if self.path.exists():
            self._load()

    def _load(self):
        with open(self.path) as f:
            for line in f:
                entry = json.loads(line)
                self._results.append(entry)
                self._completed_ids.add(entry["trial_id"])
        logger.info(f"Resumed from checkpoint: {len(self._results)} trials completed")

    def is_done(self, trial_id: int) -> bool:
        return trial_id in self._completed_ids

    def save_trial(self, trial_id: int, result: dict):
        """Record a completed trial (success or failure)."""
        entry = {"trial_id": trial_id, **result}
        self._results.append(entry)
        self._completed_ids.add(trial_id)
        self._unsaved += 1
        if self._unsaved >= self.save_every:
            self.flush()

    def flush(self):
        """Write all results to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w") as f:
            for entry in self._results:
                f.write(json.dumps(entry, default=str) + "\n")
        self._unsaved = 0

    @property
    def results(self) -> list[dict]:
        return self._results

    @property
    def n_completed(self) -> int:
        return len(self._completed_ids)


class TrialError(BaseModel):
    """Structured record of a single trial failure."""

    trial_id: int
    track_id: Any
    error_type: str
    error_message: str
    traceback: str
    context: dict = Field(default_factory=dict)


class TrialTracker:
    """Tracks per-trial outcomes with full traceability.

    Captures successes and failures separately. Failures include the specific
    data point (track_id, trial_id) and full traceback so you can reproduce.
    """

    def __init__(self):
        self.errors: list[TrialError] = []
        self.n_success: int = 0
        self.n_skipped: int = 0

    def record_success(self):
        self.n_success += 1

    def record_skip(self):
        self.n_skipped += 1

    def record_error(
        self,
        trial_id: int,
        exception: Exception,
        track_id: Any = None,
        **context,
    ):
        """Log a trial failure with full context for debugging."""
        err = TrialError(
            trial_id=trial_id,
            track_id=track_id,
            error_type=type(exception).__name__,
            error_message=str(exception),
            traceback=traceback.format_exc(),
            context=context,
        )
        self.errors.append(err)
        logger.warning(
            f"Trial {trial_id} failed ({err.error_type}): {err.error_message} "
            f"[track_id={track_id}]"
        )

    @property
    def error_rate(self) -> float:
        total = self.n_success + len(self.errors)
        return len(self.errors) / total if total > 0 else 0.0

    def summary(self) -> dict[str, Any]:
        """Summary metrics for logging."""
        return {
            "n_success": self.n_success,
            "n_errors": len(self.errors),
            "n_skipped": self.n_skipped,
            "error_rate": self.error_rate,
            "error_types": _count_by(self.errors, lambda e: e.error_type),
        }

    def error_log(self) -> list[dict]:
        """Full error details for post-hoc analysis."""
        return [
            {
                "trial_id": e.trial_id,
                "track_id": e.track_id,
                "error_type": e.error_type,
                "error_message": e.error_message,
                "traceback": e.traceback,
                "context": e.context,
            }
            for e in self.errors
        ]


def _count_by(items, key_fn) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        k = key_fn(item)
        counts[k] = counts.get(k, 0) + 1
    return counts

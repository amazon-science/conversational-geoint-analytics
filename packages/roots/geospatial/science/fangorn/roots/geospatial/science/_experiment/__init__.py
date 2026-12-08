"""Experiment infrastructure — checkpointing, evaluation protocols, tracking."""

from fangorn.roots.geospatial.science._experiment.eval_hu import (
    evaluate_hu_protocol,
    generate_test_weeks,
)
from fangorn.roots.geospatial.science._experiment.tracking import (
    Checkpoint,
    TrialTracker,
)

__all__ = ["Checkpoint", "TrialTracker", "evaluate_hu_protocol", "generate_test_weeks"]

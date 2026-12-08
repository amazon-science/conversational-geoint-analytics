"""Trajectory prediction via state-conditioned transition sampling.

Non-parametric trajectory prediction using product-kernel weighted
neighbor lookup over historical state→next-position transitions.
"""

from fangorn.roots.geospatial.science.prediction.cache import TransitionTableCache
from fangorn.roots.geospatial.science.prediction.data import (
    detect_sampling_interval,
    extract_transitions,
    prepare_track_times,
    select_eval_indices,
    to_naive_utc,
)
from fangorn.roots.geospatial.science.prediction.inference import (
    Branch,
    predict_beam,
    predict_beam_batch,
    predict_diverse,
)
from fangorn.roots.geospatial.science.prediction.metrics import (
    ade,
    ade_by_step,
    best_of_n_ade,
    best_of_n_fde,
    crps_energy,
    fde,
    fde_by_step,
    top1_ade,
    top1_fde,
)
from fangorn.roots.geospatial.science.prediction.protocol import (
    EvaluationWindow,
    count_evaluation_windows,
    densify_positions,
    iter_evaluation_windows,
)
from fangorn.roots.geospatial.science.prediction.scoring import (
    RouteDeviationRecord,
    evaluate_route_deviations,
)
from fangorn.roots.geospatial.science.prediction.subsampling import (
    DrawDiscipline,
    SubsetAxis,
    SubsetManifest,
    TrackPool,
    TrainingSubset,
    build_subset_manifest,
    draw_track_keys,
    draw_transition_indices,
    materialize_subset,
    split_by_time,
    subset_overlap,
    temporal_prefix_keys,
    temporal_prefix_window,
    write_subsets,
)
from fangorn.roots.geospatial.science.prediction.transition_table import (
    KernelConfig,
    TransitionTable,
)

__all__ = [
    "Branch",
    "DrawDiscipline",
    "EvaluationWindow",
    "KernelConfig",
    "RouteDeviationRecord",
    "SubsetAxis",
    "SubsetManifest",
    "TrackPool",
    "TrainingSubset",
    "TransitionTable",
    "TransitionTableCache",
    "ade",
    "ade_by_step",
    "best_of_n_ade",
    "best_of_n_fde",
    "build_subset_manifest",
    "count_evaluation_windows",
    "crps_energy",
    "densify_positions",
    "detect_sampling_interval",
    "draw_track_keys",
    "draw_transition_indices",
    "evaluate_route_deviations",
    "extract_transitions",
    "fde",
    "fde_by_step",
    "iter_evaluation_windows",
    "materialize_subset",
    "predict_beam",
    "predict_beam_batch",
    "predict_diverse",
    "prepare_track_times",
    "select_eval_indices",
    "split_by_time",
    "subset_overlap",
    "temporal_prefix_keys",
    "temporal_prefix_window",
    "to_naive_utc",
    "top1_ade",
    "top1_fde",
    "write_subsets",
]

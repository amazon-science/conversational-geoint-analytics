"""Reproducible training-data subsampling for data-efficiency experiments.

A data-efficiency claim compares models trained on reduced data, so the reduction has to be
recorded, shareable and identical for every method being compared. Two properties make that
work:

**Manifests key on group keys, not row offsets.** A manifest records which tracks a subset
holds and a fingerprint of the pool it came from, so a re-sort or a re-export cannot quietly
turn the same manifest into a different subset. :func:`materialize_subset` checks the
fingerprint.

**Axes are not interchangeable.** ``SubsetAxis.TRACK`` removes whole tracks, which is what a
sequence model can also be trained on. ``TRANSITION`` thins the rows of an extracted
transition table, which only a non-parametric method has -- so it is not a reduction a
learned baseline can be given, and requesting shareable output from a transition-axis subset
raises rather than returning something that merely looks comparable.
``TEMPORAL_PREFIX`` takes the earliest share of the collection window.

Draws use a fresh generator per (fraction, draw), so a fraction's subset does not depend on
which other fractions were requested or in what order.
"""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col

__all__ = [
    "DrawDiscipline",
    "SubsetAxis",
    "SubsetManifest",
    "TrackPool",
    "TrainingSubset",
    "build_subset_manifest",
    "draw_track_keys",
    "draw_transition_indices",
    "materialize_subset",
    "split_by_time",
    "subset_overlap",
    "temporal_prefix_keys",
    "temporal_prefix_window",
    "write_subsets",
]

DEFAULT_SEED = 42
DEFAULT_GROUP_COL = "CRAFT_ID"
DEFAULT_TIME_COL = "TIMESTAMP"
MIN_GROUPS = 10
MIN_TRANSITIONS = 1000


class SubsetAxis(str, Enum):
    """Which axis the training data is reduced along."""

    TRACK = "track"
    """Sample whole groups (a craft, or a voyage if the frame carries a voyage id).
    Removes entire routes, so spatial support shrinks — the harder reduction, and the one
    a trajectory-trained baseline can also consume."""

    TRANSITION = "transition"
    """Thin an extracted transition table. Every route survives; only neighbour density
    falls. Non-parametric predictor only — not shareable with a sequence model."""

    TEMPORAL_PREFIX = "temporal_prefix"
    """Take the earliest fraction of the pool by time. Models "we have been collecting for
    N weeks", which is what a new-region deployment actually looks like, and is harder than
    random sampling because a contiguous early window can miss seasonal routes entirely
    rather than thinning them."""

    @property
    def is_shareable(self) -> bool:
        """Whether a trajectory-trained baseline can also train on this axis's output."""
        return self is not SubsetAxis.TRANSITION


class DrawDiscipline(str, Enum):
    """How successive random draws are sequenced. See the module docstring."""

    INDEPENDENT = "independent"


class TrackPool(BaseModel):
    """The ordered set of group keys a subset may be drawn from, plus a fingerprint.

    Frozen because :attr:`fingerprint` describes :attr:`keys`: mutating the keys of a live
    pool would leave a digest that no longer identifies what the pool holds.

    Attributes:
        keys: Group key values, in a canonical (sorted) order.
        group_col: The column the keys came from.
        fingerprint: Digest of the keys, for detecting pool drift.
    """

    # frozen for the reason above; extra="forbid" to keep the constructor as strict as the
    # frozen dataclass this replaced, which raised TypeError on an unrecognised keyword.
    model_config = ConfigDict(frozen=True, extra="forbid")

    keys: tuple[Any, ...]
    group_col: str
    fingerprint: str

    def __len__(self) -> int:
        return len(self.keys)

    @classmethod
    def from_frame(cls, df: pd.DataFrame, group_col: str | None = None) -> TrackPool:
        """Build a pool from a track frame.

        Args:
            df: Observations. Must carry the group column.
            group_col: Column identifying a group. Defaults to ``CRAFT_ID``, resolved
                case-insensitively. Pass a voyage column to reduce by voyage instead of by
                craft — a materially different (finer) reduction.
        """
        col = resolve_col(df, group_col or DEFAULT_GROUP_COL)
        keys = tuple(sorted(df[col].dropna().unique().tolist()))
        return cls(keys=keys, group_col=col, fingerprint=_fingerprint_keys(keys))


def _fingerprint_keys(keys) -> str:
    """Stable digest of a key set's identity and order."""
    h = hashlib.sha256()
    h.update(str(len(keys)).encode())
    for k in keys:
        h.update(str(k).encode())
        h.update(b"\x00")
    return h.hexdigest()[:16]


def split_by_time(
    df: pd.DataFrame, boundary: str | pd.Timestamp, time_col: str | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split observations into before/after a timestamp boundary.

    Generalises the Jan–Nov / December split the sparsity experiment uses. That split
    exists because the paper's March test set cannot be reused here: the training set is
    what shrinks, and March is already carved out of it, so a separate held-back month is
    needed to keep evaluation temporally disjoint at every fraction.

    Args:
        df: Observations.
        boundary: Timestamps strictly before this go to train, the rest to test.
        time_col: Timestamp column. Defaults to ``TIMESTAMP``.

    Returns:
        ``(train, test)`` frames.
    """
    col = resolve_col(df, time_col or DEFAULT_TIME_COL)
    times = parse_timestamps(df[col])
    cut = pd.Timestamp(boundary)
    if times.dt.tz is not None and cut.tz is None:
        cut = cut.tz_localize(times.dt.tz)
    before = times < cut
    return df.loc[before].copy(), df.loc[~before].copy()


def _n_select(pool_size: int, fraction: float, minimum: int = MIN_GROUPS) -> int:
    """How many groups a fraction selects.

    ``int()`` truncation and the floor are deliberate: they are what the reported runs
    used, so changing them would move every previously reported number.
    """
    return max(minimum, int(pool_size * fraction))


def draw_track_keys(
    pool: TrackPool,
    fraction: float,
    seed: int = DEFAULT_SEED,
    minimum: int = MIN_GROUPS,
) -> tuple[Any, ...]:
    """Sample group keys for one fraction, independently of any other fraction."""
    n = _n_select(len(pool), fraction, minimum)
    if n >= len(pool):
        return pool.keys
    idx = np.random.default_rng(seed).choice(len(pool), n, replace=False)
    return tuple(pool.keys[int(i)] for i in sorted(idx))


def temporal_prefix_window(
    df: pd.DataFrame,
    fraction: float,
    time_col: str | None = None,
    by: str = "span",
) -> pd.Timestamp:
    """The timestamp cutoff for the earliest `fraction` of a collection window.

    Args:
        df: The pool.
        fraction: Share of the window to keep.
        time_col: Timestamp column.
        by: ``"span"`` measures elapsed calendar time; ``"observations"`` measures the share
            of rows. These differ sharply on unevenly sampled data -- on the DMA feed 10% of
            the calendar holds about 25% of the observations -- so the choice is explicit and
            recorded rather than defaulted silently.

    Returns:
        The cutoff timestamp; observations at or before it form the prefix.
    """
    if by not in ("span", "observations"):
        raise ValueError(f"by must be 'span' or 'observations', got {by!r}")
    times = parse_timestamps(df[resolve_col(df, time_col or DEFAULT_TIME_COL)])
    if by == "observations":
        return pd.Timestamp(times.quantile(float(fraction)))
    start, end = times.min(), times.max()
    return start + (end - start) * float(fraction)


def temporal_prefix_keys(
    df: pd.DataFrame,
    fraction: float,
    group_col: str | None = None,
    time_col: str | None = None,
    by: str = "span",
) -> tuple[Any, ...]:
    """The groups observed within the earliest `fraction` of the time span.

    Reported for provenance; the window returned by :func:`temporal_prefix_window` is what
    defines the subset, since a group may be present in the window with only part of its
    track.
    """
    gcol = resolve_col(df, group_col or DEFAULT_GROUP_COL)
    tcol = resolve_col(df, time_col or DEFAULT_TIME_COL)
    cutoff = temporal_prefix_window(df, fraction, tcol, by=by)
    within = parse_timestamps(df[tcol]) <= cutoff
    return tuple(sorted(df.loc[within, gcol].dropna().unique().tolist()))


def draw_transition_indices(
    n_transitions: int,
    fraction: float,
    seed: int = DEFAULT_SEED,
    cap: int | None = None,
    minimum: int = MIN_TRANSITIONS,
) -> np.ndarray:
    """Thin an extracted transition table. Non-parametric predictor only.

    The cap is applied *after* the fraction, matching the paper's protocol, so the
    reported transition counts remain reproducible. See :attr:`SubsetAxis.TRANSITION` for
    why this output must not be presented as comparable to a baseline's training subset.
    """
    rng = np.random.default_rng(seed)
    n = max(minimum, int(n_transitions * fraction))
    if n >= n_transitions:
        idx = np.arange(n_transitions)
    else:
        idx = rng.choice(n_transitions, n, replace=False)
    if cap is not None and len(idx) > cap:
        idx = rng.choice(idx, cap, replace=False)
    return np.sort(idx)


class TrainingSubset(BaseModel):
    """One reduced training set: which groups, and how they were chosen.

    Attributes:
        duplicate_of: Set when this subset's key set is identical to an earlier one — most
            commonly at ``fraction=1.0``, where every draw is the whole pool. It matters
            beyond saving disk: a duplicate draw carries no subset variability, so counting
            it as a replicate would report a spuriously tight interval.
    """

    # extra="forbid" so an unrecognised field in a stored manifest fails loudly. A
    # reproducibility record that silently ignores what it cannot interpret is worse than
    # one that refuses to load.
    model_config = ConfigDict(extra="forbid")

    axis: str
    fraction: float
    draw: int
    seed: int
    keys: list[Any]
    n_observations: int | None = None
    path: str | None = None
    duplicate_of: str | None = None
    time_end: str | None = None
    """Closing timestamp for a temporal-prefix subset. The window, not the key list, is
    what defines such a subset — a group may appear in it with only part of its track."""

    @property
    def size(self) -> int:
        return len(self.keys)

    @property
    def is_replicate(self) -> bool:
        """Whether this draw is an independent replicate of its fraction."""
        return self.duplicate_of is None


class SubsetManifest(BaseModel):
    """A reproducibility record both methods' training jobs can be driven from."""

    model_config = ConfigDict(extra="forbid")

    pool_fingerprint: str
    pool_size: int
    group_col: str
    axis: str
    discipline: str
    base_seed: int
    time_boundary: str | None = None
    # The timestamp column a temporal-prefix ``time_end`` was computed on, so
    # materialisation truncates on the same column. A manifest without the field
    # was built on the ``TIMESTAMP`` default, so that is what it loads as.
    time_col: str = DEFAULT_TIME_COL
    notes: str = ""
    # Declared last because ``model_dump()`` follows declaration order, and the hand-written
    # writer this replaced emitted ``subsets`` last. Keeping the order makes a regenerated
    # manifest byte-identical to one written before the migration.
    subsets: list[TrainingSubset] = Field(default_factory=list)

    def fractions(self) -> list[float]:
        return sorted({s.fraction for s in self.subsets}, reverse=True)

    def draws(self) -> list[int]:
        return sorted({s.draw for s in self.subsets})

    def get(self, fraction: float, draw: int = 0) -> TrainingSubset:
        for s in self.subsets:
            if s.fraction == fraction and s.draw == draw:
                return s
        raise KeyError(f"no subset for fraction={fraction} draw={draw}")

    def write(self, path: str | Path) -> Path:
        """Serialize this manifest to JSON at ``path``, creating parent directories.

        ``model_dump()`` rather than a hand-written field list, because a list forgets new
        fields: the first version of this dropped ``duplicate_of`` and ``time_end`` on write,
        so a reloaded manifest could not distinguish a duplicated draw from a replicate.

        ``default=str`` stringifies group keys JSON has no type for — a numpy integer, or a
        Timestamp — so ``keys`` reloads as strings for such pools. Kept deliberately: it is
        the format every manifest already written is in.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(self.model_dump(), f, indent=2, default=str)
        return path

    @classmethod
    def read(cls, path: str | Path) -> SubsetManifest:
        """Load a manifest written by :meth:`write`.

        A payload carrying a field this version does not recognise is rejected rather than
        ignored — a reproducibility record that quietly discards part of itself is worse
        than one that refuses to load.
        """
        return cls.model_validate(json.loads(Path(path).read_text()))

    def validate_against(self, pool: TrackPool, strict: bool = True) -> list[str]:
        """Check this manifest still describes `pool`; return the problems found.

        A mismatch is otherwise silent — the keys would still filter to *something*, just
        not the groups the recorded run used, and every comparison downstream would be
        wrong with nothing failing.
        """
        problems: list[str] = []
        if len(pool) != self.pool_size:
            problems.append(f"pool size {len(pool)} != manifest {self.pool_size}")
        if pool.fingerprint != self.pool_fingerprint:
            problems.append(
                f"pool fingerprint {pool.fingerprint} != manifest {self.pool_fingerprint} "
                "— the recorded keys were drawn from a different pool"
            )
        if pool.group_col != self.group_col:
            problems.append(
                f"group column {pool.group_col!r} != manifest {self.group_col!r}"
            )
        known = set(pool.keys)
        for s in self.subsets:
            missing = [k for k in s.keys if k not in known]
            if missing:
                problems.append(
                    f"subset fraction={s.fraction} draw={s.draw} names {len(missing)} "
                    f"keys absent from the pool (e.g. {missing[:3]})"
                )
        if problems and strict:
            raise ValueError(
                "manifest does not match pool:\n  " + "\n  ".join(problems)
            )
        return problems


def build_subset_manifest(
    df: pd.DataFrame,
    fractions: list[float],
    axis: SubsetAxis = SubsetAxis.TRACK,
    draws: int = 1,
    base_seed: int = DEFAULT_SEED,
    discipline: DrawDiscipline = DrawDiscipline.INDEPENDENT,
    group_col: str | None = None,
    time_col: str | None = None,
    time_boundary: str | None = None,
    prefix_by: str = "span",
    notes: str = "",
) -> SubsetManifest:
    """Draw every (fraction, draw) subset and record them in one manifest.

    Args:
        df: The pool to draw from.
        fractions: Shares of the pool to draw, as fractions of its groups.
        draws: Independent draws per fraction. More than one gives an interval over
            *which* tracks were available, which is usually the dominant uncertainty.
        axis: Which reduction to apply; see the module docstring.
        discipline: How draws are sequenced. Recorded in the manifest.
        base_seed: Draw *d* uses ``base_seed + d``.
        group_col: Column identifying a track.
        time_col: Timestamp column, for the temporal-prefix axis.
        prefix_by: For that axis, whether a fraction means elapsed time or observations.
        time_boundary: Optional evaluation boundary to record.
        notes: Free text stored in the manifest.

    Returns:
        A manifest carrying the drawn keys and a fingerprint of the pool, so a subset can
        later be checked against the frame it is materialised from.
    """
    if axis is SubsetAxis.TRANSITION:
        raise ValueError(
            "SubsetAxis.TRANSITION indexes an extracted transition table rather than a "
            "track frame, and is not shareable with a trajectory-trained baseline. Call "
            "draw_transition_indices() directly."
        )

    pool = TrackPool.from_frame(df, group_col)
    manifest = SubsetManifest(
        pool_fingerprint=pool.fingerprint,
        pool_size=len(pool),
        group_col=pool.group_col,
        axis=axis.value,
        discipline=discipline.value,
        base_seed=base_seed,
        time_boundary=str(time_boundary) if time_boundary else None,
        time_col=time_col or DEFAULT_TIME_COL,
        notes=notes,
    )

    if axis is SubsetAxis.TEMPORAL_PREFIX:
        # A prefix has nothing to randomise, so repeating it would emit identical subsets.
        for fraction in fractions:
            cutoff = temporal_prefix_window(df, fraction, time_col, by=prefix_by)
            keys = temporal_prefix_keys(
                df, fraction, pool.group_col, time_col, by=prefix_by
            )
            manifest.subsets.append(
                TrainingSubset(
                    axis=axis.value,
                    fraction=fraction,
                    draw=0,
                    seed=base_seed,
                    keys=list(keys),
                    time_end=str(cutoff),
                )
            )
        return manifest

    for draw in range(draws):
        seed = base_seed + draw
        for fraction in fractions:
            manifest.subsets.append(
                TrainingSubset(
                    axis=axis.value,
                    fraction=fraction,
                    draw=draw,
                    seed=seed,
                    keys=list(draw_track_keys(pool, fraction, seed)),
                )
            )
    return manifest


def materialize_subset(
    df: pd.DataFrame,
    manifest: SubsetManifest,
    fraction: float,
    draw: int = 0,
    validate: bool = True,
) -> pd.DataFrame:
    """Return the observations belonging to one recorded subset.

    A temporal-prefix subset is truncated to its collection window rather than merely
    filtered to its keys, so the result is the window and not those craft's whole tracks.

    Args:
        df: The frame the manifest was drawn from.
        manifest: The recorded manifest.
        fraction: Which fraction to materialise.
        draw: Which draw of that fraction.
        validate: Check the manifest still matches this frame's pool first. Leave on
            unless you have already validated.
    """
    subset = manifest.get(fraction, draw)
    if not SubsetAxis(subset.axis).is_shareable:
        raise ValueError(
            f"axis {subset.axis!r} does not select observations, so it cannot produce a "
            "training frame. Use SubsetAxis.TRACK or SubsetAxis.TEMPORAL_PREFIX for data "
            "both methods must see."
        )
    if validate:
        manifest.validate_against(TrackPool.from_frame(df, manifest.group_col))
    col = resolve_col(df, manifest.group_col)
    selected = df.loc[df[col].isin(set(subset.keys))]
    if subset.time_end is not None:
        # Truncate to the window: keys alone would return those craft's complete tracks.
        tcol = resolve_col(df, manifest.time_col)
        selected = selected.loc[
            parse_timestamps(selected[tcol]) <= pd.Timestamp(subset.time_end)
        ]
    return selected.copy()


def write_subsets(
    df: pd.DataFrame,
    manifest: SubsetManifest,
    output_dir: str | Path,
    manifest_name: str = "manifest.json",
) -> Path:
    """Materialise every subset to parquet and write the manifest beside them.

    Subsets with identical key sets are written once and the duplicates record
    ``duplicate_of``. At fraction 1.0 every draw is the whole pool, so ten draws would
    otherwise be ten copies of one file.

    Persisting the subsets matters for cost as much as reproducibility: a training job and
    an evaluation job that each re-derive their own subset are one code change away from
    disagreeing, and re-deriving is wasted work when several jobs read the same reduction.

    Returns:
        Path to the written manifest.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    pool = TrackPool.from_frame(df, manifest.group_col)
    manifest.validate_against(pool)

    # Identical key sets are written once; see the docstring.
    written: dict[frozenset, tuple[str, int]] = {}

    for subset in manifest.subsets:
        signature = frozenset(subset.keys)
        if signature in written:
            path_str, n_obs = written[signature]
            subset.path = path_str
            subset.n_observations = n_obs
            subset.duplicate_of = path_str
            continue

        frame = materialize_subset(
            df, manifest, subset.fraction, subset.draw, validate=False
        )
        name = f"{manifest.axis}_frac{subset.fraction:g}_draw{subset.draw}.parquet"
        path = output_dir / name
        frame.to_parquet(path, index=False)
        subset.n_observations = len(frame)
        subset.path = str(path)
        written[signature] = (str(path), len(frame))

    return manifest.write(output_dir / manifest_name)


def subset_overlap(a, b) -> float:
    """Fraction of `a`'s keys also in `b` — for auditing whether two subsets agree.

    1.0 means identical selections; a value near the sampling fraction means the two are
    effectively independent draws, which is the difference between "same construction" and
    "same data".
    """
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa) if sa else 0.0

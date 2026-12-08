"""Tests for prediction.subsampling.

These pin the behaviours that keep a data-efficiency comparison honest: draws that do not
depend on which other fractions were requested, the axis asymmetry, and the binding between
recorded keys and the pool they came from.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pydantic import BaseModel, ValidationError

from fangorn.roots.geospatial.science.prediction.subsampling import (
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


def make_frame(
    n_craft: int = 100, obs_per_craft: int = 20, start: str = "2019-01-01"
) -> pd.DataFrame:
    """Track frame in the shared column vocabulary, one craft starting each hour."""
    rows = []
    base = pd.Timestamp(start)
    for c in range(n_craft):
        t0 = base + pd.Timedelta(hours=c)
        for i in range(obs_per_craft):
            rows.append({
                "CRAFT_ID": 200000000 + c,
                "LAT": 56.0 + 0.001 * i,
                "LON": 11.0 + 0.001 * i,
                "SPEED": 10.0,
                "COURSE": 45.0,
                "TIMESTAMP": t0 + pd.Timedelta(minutes=10 * i),
            })
    return pd.DataFrame(rows)


@pytest.fixture
def frame() -> pd.DataFrame:
    return make_frame()


@pytest.fixture
def pool(frame) -> TrackPool:
    return TrackPool.from_frame(frame)


class TestTrackPool:
    def test_collects_unique_group_keys(self, frame, pool):
        assert len(pool) == frame["CRAFT_ID"].nunique()

    def test_resolves_the_group_column_case_insensitively(self, frame):
        renamed = frame.rename(columns={"CRAFT_ID": "craft_id"})
        assert len(TrackPool.from_frame(renamed)) == frame["CRAFT_ID"].nunique()

    def test_accepts_an_explicit_group_column(self, frame):
        frame = frame.copy()
        frame["VOYAGE_ID"] = frame["CRAFT_ID"].astype(str) + "-a"
        assert TrackPool.from_frame(frame, "VOYAGE_ID").group_col == "VOYAGE_ID"

    def test_fingerprint_is_stable(self, frame):
        assert (
            TrackPool.from_frame(frame).fingerprint
            == TrackPool.from_frame(frame).fingerprint
        )

    def test_fingerprint_changes_when_the_pool_changes(self, frame):
        smaller = frame[frame["CRAFT_ID"] != frame["CRAFT_ID"].iloc[0]]
        assert (
            TrackPool.from_frame(smaller).fingerprint
            != TrackPool.from_frame(frame).fingerprint
        )

    def test_fingerprint_ignores_row_order(self, frame):
        """Keys are canonically ordered, so a re-sorted frame is the same pool."""
        shuffled = frame.sample(frac=1.0, random_state=0)
        assert (
            TrackPool.from_frame(shuffled).fingerprint
            == TrackPool.from_frame(frame).fingerprint
        )

    def test_is_frozen(self, pool):
        """The fingerprint describes the keys, so a live pool must not be reassignable."""
        with pytest.raises(ValidationError):
            pool.keys = ()

    def test_validation_does_not_coerce_keys(self):
        """``keys`` is ``Any``, so a pool holds what it was given.

        A pool is compared against a manifest's key list, so a key changing type on
        construction would change what ``validate_against`` accepts.
        """
        keys = (np.int64(7), pd.Timestamp("2019-01-01"), "MMSI-1", 3)
        pool = TrackPool(keys=keys, group_col="CRAFT_ID", fingerprint="f")
        assert pool.keys == keys
        assert [type(k) for k in pool.keys] == [type(k) for k in keys]

    def test_from_frame_yields_native_python_keys(self, frame):
        """``.tolist()`` in from_frame, not validation, is what drops numpy scalar types."""
        keys = TrackPool.from_frame(frame).keys
        assert [type(k) for k in keys] == [
            type(k) for k in sorted(frame["CRAFT_ID"].unique().tolist())
        ]
        assert not any(isinstance(k, np.generic) for k in keys)


class TestSplitByTime:
    def test_splits_on_the_boundary(self, frame):
        train, test = split_by_time(frame, "2019-01-03")
        assert len(train) + len(test) == len(frame)
        assert train["TIMESTAMP"].max() < pd.Timestamp("2019-01-03")
        assert test["TIMESTAMP"].min() >= pd.Timestamp("2019-01-03")

    def test_boundary_is_exclusive_for_train(self, frame):
        train, _ = split_by_time(frame, frame["TIMESTAMP"].min())
        assert len(train) == 0


class TestDrawDiscipline:
    def test_independent_draw_does_not_depend_on_other_fractions(self, pool):
        """The defect: a fraction's subset must not change because another was requested."""
        alone = draw_track_keys(pool, 0.1, seed=42)
        draw_track_keys(pool, 0.5, seed=42)
        assert draw_track_keys(pool, 0.1, seed=42) == alone

    def test_seeds_change_the_draw(self, pool):
        assert draw_track_keys(pool, 0.2, seed=42) != draw_track_keys(
            pool, 0.2, seed=43
        )

    def test_full_fraction_returns_the_whole_pool(self, pool):
        assert draw_track_keys(pool, 1.0, seed=42) == pool.keys

    def test_keys_are_unique_and_from_the_pool(self, pool):
        keys = draw_track_keys(pool, 0.3, seed=7)
        assert len(set(keys)) == len(keys)
        assert set(keys) <= set(pool.keys)

    def test_floor_applies_to_tiny_fractions(self, pool):
        assert len(draw_track_keys(pool, 0.0001, seed=42)) == 10


class TestTemporalPrefix:
    def test_selects_the_earliest_groups(self, frame):
        keys = temporal_prefix_keys(frame, 0.1)
        firsts = frame.groupby("CRAFT_ID")["TIMESTAMP"].min()
        chosen, rest = firsts[list(keys)], firsts.drop(list(keys))
        assert chosen.max() <= rest.min()

    def test_is_deterministic(self, frame):
        assert temporal_prefix_keys(frame, 0.25) == temporal_prefix_keys(frame, 0.25)

    def test_window_closes_at_a_fraction_of_the_span(self, frame):
        times = frame["TIMESTAMP"]
        span = times.max() - times.min()
        cutoff = temporal_prefix_window(frame, 0.25)
        assert abs((cutoff - times.min()) - span * 0.25) < pd.Timedelta(seconds=1)

    def test_materialized_subset_is_truncated_to_the_window(self, frame):
        """The defect this replaced: selecting early craft kept their whole tracks."""
        m = build_subset_manifest(frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX)
        out = materialize_subset(frame, m, 0.1)
        assert out["TIMESTAMP"].max() <= pd.Timestamp(m.get(0.1).time_end)

    def test_truncation_uses_the_time_column_the_manifest_was_built_on(self, frame):
        """A manifest built on another time column truncates on that column."""
        renamed = frame.rename(columns={"TIMESTAMP": "OBS_TIME"})
        m = build_subset_manifest(
            renamed, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX, time_col="OBS_TIME"
        )
        out = materialize_subset(renamed, m, 0.1)
        # Hand check: the span is 99 h of staggered starts + 190 min of track,
        # 6130 min, so the 10% window closes 613 min in. Craft c starts at 60c min
        # and reports every 10 min (20 fixes): craft 0-7 fit whole (160 rows),
        # craft 8, 9, 10 contribute 14, 8 and 2 fixes. 160 + 24 = 184.
        assert m.time_col == "OBS_TIME"
        assert len(out) == 184

    def test_an_unrelated_timestamp_column_is_not_used_for_truncation(self, frame):
        """With a ``TIMESTAMP`` column present too, the wrong one must not win."""
        both = frame.rename(columns={"TIMESTAMP": "OBS_TIME"})
        both["TIMESTAMP"] = pd.Timestamp("2030-01-01")
        m = build_subset_manifest(
            both, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX, time_col="OBS_TIME"
        )
        assert len(materialize_subset(both, m, 0.1)) == 184

    def test_a_manifest_without_time_col_defaults_to_timestamp(self, frame, tmp_path):
        """Manifests written before ``time_col`` was recorded still load and truncate."""
        m = build_subset_manifest(frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX)
        payload = m.model_dump()
        del payload["time_col"]
        old = SubsetManifest.model_validate(payload)
        assert old.time_col == "TIMESTAMP"
        assert len(materialize_subset(frame, old, 0.1)) == 184

    def test_window_yields_far_less_data_than_whole_tracks(self, frame):
        """A collection window must not hand over data from beyond it."""
        m = build_subset_manifest(frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX)
        windowed = materialize_subset(frame, m, 0.1)
        whole_tracks = frame[frame["CRAFT_ID"].isin(set(m.get(0.1).keys))]
        assert len(windowed) < len(whole_tracks)

    def test_by_observations_holds_the_requested_share_of_rows(self, frame):
        """ "5% of the calendar" and "5% of the data" are different questions."""
        m = build_subset_manifest(
            frame, [0.25], axis=SubsetAxis.TEMPORAL_PREFIX, prefix_by="observations"
        )
        out = materialize_subset(frame, m, 0.25)
        assert 0.2 * len(frame) <= len(out) <= 0.3 * len(frame)

    def test_by_span_and_by_observations_can_differ(self, frame):
        """Uneven density over time makes the two notions diverge."""
        skewed = pd.concat(
            [frame, frame[frame["TIMESTAMP"] < "2019-01-02"]], ignore_index=True
        )
        by_span = temporal_prefix_window(skewed, 0.5, by="span")
        by_obs = temporal_prefix_window(skewed, 0.5, by="observations")
        assert by_obs != by_span

    def test_rejects_an_unknown_by(self, frame):
        with pytest.raises(ValueError, match="span"):
            temporal_prefix_window(frame, 0.5, by="nonsense")

    def test_records_the_window_boundary(self, frame):
        m = build_subset_manifest(frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX)
        assert m.get(0.1).time_end is not None

    def test_track_axis_records_no_window(self, frame):
        m = build_subset_manifest(frame, [0.1])
        assert m.get(0.1).time_end is None

    def test_differs_from_a_random_draw(self, frame, pool):
        prefix = temporal_prefix_keys(frame, 0.2)
        random_draw = draw_track_keys(pool, 0.2, seed=42)
        assert set(prefix) != set(random_draw)


class TestTransitionAxis:
    def test_reproduces_the_published_counts(self):
        """Fractions of the 686,052-transition Jan–Nov pool behind the published table."""
        assert len(draw_transition_indices(686_052, 0.1, cap=150_000)) == 68_605
        assert len(draw_transition_indices(686_052, 0.05, cap=150_000)) == 34_302
        assert len(draw_transition_indices(686_052, 0.01, cap=150_000)) == 6_860

    def test_cap_applies_after_the_fraction(self):
        assert len(draw_transition_indices(686_052, 0.5, cap=150_000)) == 150_000

    def test_uncapped_keeps_the_whole_fraction(self):
        assert len(draw_transition_indices(686_052, 0.5, cap=None)) == 343_026

    def test_indices_are_sorted(self):
        idx = draw_transition_indices(10_000, 0.1, seed=3, minimum=10)
        assert np.array_equal(idx, np.sort(idx))

    def test_only_the_transition_axis_is_unshareable(self):
        assert SubsetAxis.TRANSITION.is_shareable is False
        assert SubsetAxis.TRACK.is_shareable is True
        assert SubsetAxis.TEMPORAL_PREFIX.is_shareable is True


class TestManifest:
    def test_records_the_axis_and_discipline(self, frame):
        """A manifest must say how it was drawn, so a subset can be traced back later."""
        m = build_subset_manifest(frame, [0.5])
        assert m.axis == "track"
        assert m.discipline == "independent"

    def test_round_trips_through_json(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.5, 0.1], draws=2)
        back = SubsetManifest.read(m.write(tmp_path / "m.json"))
        assert back.pool_fingerprint == m.pool_fingerprint
        assert len(back.subsets) == len(m.subsets)
        assert back.get(0.1, draw=1).keys == m.get(0.1, draw=1).keys

    def test_draw_seeds_increment_from_the_base(self, frame):
        m = build_subset_manifest(frame, [0.1], draws=3, base_seed=42)
        assert [s.seed for s in m.subsets] == [42, 43, 44]

    def test_rejects_the_transition_axis(self, frame):
        with pytest.raises(ValueError, match="not shareable"):
            build_subset_manifest(frame, [0.1], axis=SubsetAxis.TRANSITION)

    def test_temporal_prefix_emits_a_single_draw(self, frame):
        m = build_subset_manifest(
            frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX, draws=5
        )
        assert m.draws() == [0]

    def test_validates_against_its_own_pool(self, frame, pool):
        assert build_subset_manifest(frame, [0.1]).validate_against(pool) == []

    def test_rejects_a_different_pool(self, frame):
        m = build_subset_manifest(frame, [0.1])
        other = TrackPool.from_frame(make_frame(n_craft=60))
        with pytest.raises(ValueError, match="different pool"):
            m.validate_against(other)

    def test_reports_without_raising_when_not_strict(self, frame):
        m = build_subset_manifest(frame, [0.1])
        problems = m.validate_against(
            TrackPool.from_frame(make_frame(n_craft=60)), strict=False
        )
        assert problems

    def test_unknown_fraction_raises(self, frame):
        with pytest.raises(KeyError):
            build_subset_manifest(frame, [0.1]).get(0.5)


class TestMaterialize:
    def test_returns_only_the_selected_groups(self, frame):
        m = build_subset_manifest(frame, [0.1])
        out = materialize_subset(frame, m, 0.1)
        assert set(out["CRAFT_ID"].unique()) == set(m.get(0.1).keys)

    def test_row_count_matches_the_selected_groups(self, frame):
        m = build_subset_manifest(frame, [0.1])
        out = materialize_subset(frame, m, 0.1)
        assert len(out) == 20 * len(m.get(0.1).keys)

    def test_refuses_an_unshareable_axis(self, frame):
        m = build_subset_manifest(frame, [0.1])
        m.subsets[0].axis = SubsetAxis.TRANSITION.value
        with pytest.raises(ValueError, match="cannot produce a training frame"):
            materialize_subset(frame, m, 0.1)

    def test_detects_a_mismatched_frame(self, frame):
        m = build_subset_manifest(frame, [0.1])
        with pytest.raises(ValueError, match="does not match pool"):
            materialize_subset(make_frame(n_craft=60), m, 0.1)


class TestWriteSubsets:
    def test_writes_a_parquet_per_subset_and_a_manifest(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.5, 0.1], draws=2)
        manifest_path = write_subsets(frame, m, tmp_path)
        assert manifest_path.exists()
        assert len(list(tmp_path.glob("*.parquet"))) == 4

    def test_records_paths_and_row_counts(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.1])
        write_subsets(frame, m, tmp_path)
        subset = m.get(0.1)
        assert subset.path and subset.n_observations == 20 * subset.size

    def test_written_subset_reloads_with_the_recorded_groups(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.1])
        write_subsets(frame, m, tmp_path)
        reloaded = pd.read_parquet(m.get(0.1).path)
        assert set(reloaded["CRAFT_ID"].unique()) == set(m.get(0.1).keys)

    def test_identical_key_sets_are_written_once(self, frame, tmp_path):
        """At fraction 1.0 every draw is the whole pool, so one file should be written."""
        m = build_subset_manifest(frame, [1.0], draws=3)
        write_subsets(frame, m, tmp_path)
        assert len(list(tmp_path.glob("*.parquet"))) == 1
        assert {s.path for s in m.subsets} == {m.get(1.0, 0).path}

    def test_duplicate_draws_are_marked_as_not_replicates(self, frame, tmp_path):
        """A duplicated draw carries no subset variability and must be distinguishable."""
        m = build_subset_manifest(frame, [1.0], draws=3)
        write_subsets(frame, m, tmp_path)
        assert m.get(1.0, 0).is_replicate is True
        assert m.get(1.0, 1).is_replicate is False
        assert m.get(1.0, 2).duplicate_of == m.get(1.0, 0).path

    def test_distinct_draws_are_all_written(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.1], draws=3)
        write_subsets(frame, m, tmp_path)
        assert len(list(tmp_path.glob("*.parquet"))) == 3
        assert all(s.is_replicate for s in m.subsets)

    def test_round_trip_preserves_duplicate_marking(self, frame, tmp_path):
        """A reloaded manifest must still distinguish duplicates from replicates."""
        m = build_subset_manifest(frame, [1.0], draws=3)
        path = write_subsets(frame, m, tmp_path)
        back = SubsetManifest.read(path)
        assert back.get(1.0, 0).is_replicate is True
        assert [s.is_replicate for s in back.subsets] == [True, False, False]

    def test_round_trip_preserves_the_temporal_window(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX)
        back = SubsetManifest.read(m.write(tmp_path / "m.json"))
        assert back.get(0.1).time_end == m.get(0.1).time_end

    def test_reloaded_temporal_manifest_still_truncates(self, frame, tmp_path):
        """Losing time_end on write would silently widen the collection window."""
        m = build_subset_manifest(frame, [0.1], axis=SubsetAxis.TEMPORAL_PREFIX)
        back = SubsetManifest.read(m.write(tmp_path / "m.json"))
        out = materialize_subset(frame, back, 0.1)
        assert out["TIMESTAMP"].max() <= pd.Timestamp(back.get(0.1).time_end)

    def test_persisted_manifest_still_validates(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.1])
        path = write_subsets(frame, m, tmp_path)
        SubsetManifest.read(path).validate_against(TrackPool.from_frame(frame))


class TestSubsetOverlap:
    def test_identical_selections(self):
        assert subset_overlap([1, 2, 3], [3, 2, 1]) == 1.0

    def test_disjoint_selections(self):
        assert subset_overlap([1, 2], [3, 4]) == 0.0

    def test_partial(self):
        assert subset_overlap([1, 2, 3, 4], [3, 4, 5, 6]) == 0.5

    def test_independent_draws_overlap_near_the_sampling_fraction(self, pool):
        """Two independent draws are not the same data, and this is how you can tell."""
        a = draw_track_keys(pool, 0.2, seed=1)
        b = draw_track_keys(pool, 0.2, seed=2)
        assert subset_overlap(a, b) < 0.6


class TestManifestSerialization:
    """The manifest is a persisted format, so its field list is a contract.

    ``SubsetManifest`` and ``TrainingSubset`` are Pydantic models rather than dataclasses
    with a hand-written ``to_dict()`` (AGENTS.md, and the sibling ``RouteDeviationRecord``).
    The reason is concrete: the first version of the writer listed its fields by hand and
    dropped ``duplicate_of`` and ``time_end``, so a reloaded manifest could not tell a
    duplicated draw from a replicate. These tests pin what the serializer must cover, so a
    field added to either model cannot go missing on write.
    """

    def test_every_manifest_field_is_written(self, frame, tmp_path):
        """A new field on SubsetManifest must reach the file without anyone remembering."""
        m = build_subset_manifest(frame, [0.5], draws=2)
        written = json.loads(Path(m.write(tmp_path / "m.json")).read_text())
        assert set(written) == set(SubsetManifest.model_fields)

    def test_every_subset_field_is_written(self, frame, tmp_path):
        """The regression that motivated this: duplicate_of and time_end were dropped."""
        m = build_subset_manifest(frame, [0.5], draws=2)
        written = json.loads(Path(m.write(tmp_path / "m.json")).read_text())
        for subset in written["subsets"]:
            assert set(subset) == set(TrainingSubset.model_fields)
        assert {"duplicate_of", "time_end"} <= set(TrainingSubset.model_fields)

    def test_models_are_pydantic_not_dataclasses(self):
        """Guards the convention itself, so a revert to @dataclass fails here.

        ``TrackPool`` is included even though it is never persisted: the module has no
        dataclasses left, and the exemption in
        ``tests/test_persisted_artifact_contracts.py`` is specific to the pickled
        ``TransitionTable``/``KdeGridBounds``, whose class definition is the on-disk format.
        """
        assert issubclass(SubsetManifest, BaseModel)
        assert issubclass(TrainingSubset, BaseModel)
        assert issubclass(TrackPool, BaseModel)

    def test_round_trip_preserves_every_field(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.5, 0.1], draws=2)
        back = SubsetManifest.read(m.write(tmp_path / "m.json"))
        assert back.model_dump() == m.model_dump()

    def test_an_unknown_field_is_rejected(self, frame, tmp_path):
        """A manifest naming something this version cannot interpret must not load quietly.

        Silently ignoring it would let a newer writer's subset be read as a narrower one,
        which is the failure this whole module exists to prevent.
        """
        m = build_subset_manifest(frame, [0.5])
        path = m.write(tmp_path / "m.json")
        payload = json.loads(path.read_text())
        payload["reduction_axis_v2"] = "track"
        path.write_text(json.dumps(payload))
        with pytest.raises(ValidationError, match="reduction_axis_v2"):
            SubsetManifest.read(path)

    def test_an_unknown_subset_field_is_rejected(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.5])
        path = m.write(tmp_path / "m.json")
        payload = json.loads(path.read_text())
        payload["subsets"][0]["weight"] = 1.0
        path.write_text(json.dumps(payload))
        with pytest.raises(ValidationError, match="weight"):
            SubsetManifest.read(path)

    def test_a_missing_required_field_is_rejected(self, frame, tmp_path):
        m = build_subset_manifest(frame, [0.5])
        path = m.write(tmp_path / "m.json")
        payload = json.loads(path.read_text())
        del payload["pool_fingerprint"]
        path.write_text(json.dumps(payload))
        with pytest.raises(ValidationError, match="pool_fingerprint"):
            SubsetManifest.read(path)


class TestManifestKeyTypes:
    """What JSON does to group keys, pinned because it is lossy and callers rely on it.

    ``write()`` passes ``default=str``, so a key JSON has no type for is stored as its
    string form and reloads as a string. That is the format every manifest already written
    is in, so these tests exist to make a change to it deliberate rather than incidental —
    switching to ``model_dump_json()``, for instance, would not reproduce it.
    """

    @staticmethod
    def _manifest(keys: list) -> SubsetManifest:
        return SubsetManifest(
            pool_fingerprint="deadbeef",
            pool_size=len(keys),
            group_col="CRAFT_ID",
            axis="track",
            discipline="independent",
            base_seed=42,
            subsets=[
                TrainingSubset(axis="track", fraction=1.0, draw=0, seed=42, keys=keys)
            ],
        )

    def test_plain_python_keys_survive_unchanged(self, tmp_path):
        keys = [200000001, 200000002, "NAMED"]
        back = SubsetManifest.read(self._manifest(keys).write(tmp_path / "m.json"))
        assert back.subsets[0].keys == keys

    def test_numpy_integer_keys_reload_as_strings(self, tmp_path):
        """np.int64 is not a JSON type and not an int subclass, so default=str catches it."""
        back = SubsetManifest.read(
            self._manifest([np.int64(7), np.int64(8)]).write(tmp_path / "m.json")
        )
        assert back.subsets[0].keys == ["7", "8"]

    def test_numpy_float_keys_reload_as_floats(self, tmp_path):
        """np.float64 *is* a float subclass, so json serializes it natively."""
        back = SubsetManifest.read(
            self._manifest([np.float64(1.5)]).write(tmp_path / "m.json")
        )
        assert back.subsets[0].keys == [1.5]
        assert isinstance(back.subsets[0].keys[0], float)

    def test_timestamp_keys_reload_as_strings(self, tmp_path):
        back = SubsetManifest.read(
            self._manifest([pd.Timestamp("2019-01-01")]).write(tmp_path / "m.json")
        )
        assert back.subsets[0].keys == ["2019-01-01 00:00:00"]

    def test_size_counts_keys_after_a_round_trip(self, tmp_path):
        """The size property reads keys, so a lossy round trip must not change the count."""
        m = self._manifest([np.int64(7), pd.Timestamp("2019-01-01"), "x"])
        back = SubsetManifest.read(m.write(tmp_path / "m.json"))
        assert back.subsets[0].size == m.subsets[0].size == 3

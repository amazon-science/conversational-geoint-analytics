"""Companion artifacts round-trip without pickle, and a pickle is never run.

Artifacts sit under the workspace's own prefix, where its users can write, so
loading one must not execute anything the bytes ask for.
"""

from __future__ import annotations

import pickle
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
import pytest

from fangorn.heartwood.aws import ScopedCredentials, reset_workspace_credential_provider
from fangorn.roots.geospatial.science.density.grid import KdeGridBounds
from fangorn.roots.geospatial.science.kde import (
    CompositeCyclicDecayKernel,
    CyclicKernel,
    DecayKernel,
    GaussianKernel,
    ProductKDE,
    SpatialKernel,
    VonMisesKernel,
)
from fangorn.roots.geospatial.science.prediction.transition_table import (
    KernelConfig,
    TransitionTable,
)
from fangorn.roots.geospatial.spatial_analytics.services.artifact_codec import (
    ArtifactFormatError,
    decode_artifact,
    encode_artifact,
)
from fangorn.roots.geospatial.spatial_analytics.services.artifacts import load_artifact

WS = "ws-0123456789ab"
_EXECUTED: list[str] = []


class _Exploit:
    """A pickle payload that records it ran (stands in for os.system)."""

    def __reduce__(self):
        return (_EXECUTED.append, ("pwned",))


@pytest.fixture
def executed():
    _EXECUTED.clear()
    yield _EXECUTED
    _EXECUTED.clear()


@pytest.fixture
def rng() -> np.random.Generator:
    return np.random.default_rng(7)


@pytest.fixture
def full_kde(rng) -> ProductKDE:
    n = 60
    lats = 36.8 + rng.random(n) * 0.2
    lons = -76.3 + rng.random(n) * 0.2
    sk = SpatialKernel(bandwidth_km=2.0, adaptive=True)
    sk.fit(lats, lons)
    times = pd.date_range("2026-01-01", periods=n, freq="h").to_numpy()
    cell_periods = {
        "c1": pd.DataFrame({"period_hours": [24.0, 12.0], "power_fraction": [3, 1]})
    }
    cyclic = CyclicKernel(
        cell_periods=cell_periods,
        obs_groups=np.array(["c1", "c2"] * (n // 2), dtype=object),
    )
    return ProductKDE(
        kernels={
            "space": sk,
            "time": CompositeCyclicDecayKernel(
                cyclic=cyclic, decay=DecayKernel(halflife_hours=48.0)
            ),
            "speed": GaussianKernel(bandwidth=1.5),
            "bearing": VonMisesKernel(kappa=4.0),
        },
        data={
            "space": np.column_stack([lats, lons]),
            # Timestamps as an object array of strings, as a pandas string
            # column hands them over.
            "time": np.array([str(t) for t in times], dtype=object),
            "speed": rng.random(n) * 10,
            "bearing": rng.random(n) * 360,
        },
    )


class TestRoundTrip:
    def test_product_kde_evaluates_identically(self, full_kde):
        restored = decode_artifact(encode_artifact(full_kde))

        assert isinstance(restored, ProductKDE)
        assert set(restored.kernels) == set(full_kde.kernels)
        assert restored._spatial_key == "space"
        assert restored.n == full_kde.n
        query = {
            "space": (36.9, -76.2),
            "time": pd.Timestamp("2026-01-02T05:00"),
            "speed": 4.0,
            "bearing": 90.0,
        }
        assert restored.evaluate(query) == pytest.approx(full_kde.evaluate(query))
        lats = np.array([36.85, 36.9, 36.95])
        lons = np.array([-76.25, -76.2, -76.15])
        np.testing.assert_allclose(
            restored.evaluate_particles(lats, lons),
            full_kde.evaluate_particles(lats, lons),
        )

    def test_bounds_hotspots_and_corridors(self):
        bounds = KdeGridBounds(1.0, 2.0, 3.0, 4.0)
        hotspots = [
            {
                "centroid": (36.9, -76.2),
                "peak_density": np.float64(0.5),
                "area_cells": 4,
                "boundary": [(36.8, -76.3), (36.9, -76.1), (37.0, -76.2)],
                "label": None,
            }
        ]
        corridors = [
            {
                "origin": 0,
                "destination": 1,
                "route_coords": [[36.9, -76.2], [37.0, -76.1]],
                "bearing_modes": {"kappa": float("nan")},
            }
        ]

        assert decode_artifact(encode_artifact(bounds)) == bounds
        assert decode_artifact(encode_artifact(hotspots)) == hotspots
        restored = decode_artifact(encode_artifact(corridors))
        assert restored[0]["route_coords"] == corridors[0]["route_coords"]
        assert np.isnan(restored[0]["bearing_modes"]["kappa"])

    def test_transition_table(self, rng):
        n = 30
        transitions = {
            "curr_lat": 36.8 + rng.random(n) * 0.1,
            "curr_lon": -76.3 + rng.random(n) * 0.1,
            "curr_sog": rng.random(n) * 10,
            "curr_cog": rng.random(n) * 360,
            "curr_hour": rng.random(n) * 24,
            "curr_dow": rng.integers(0, 7, n),
            "next_lat": 36.8 + rng.random(n) * 0.1,
            "next_lon": -76.3 + rng.random(n) * 0.1,
            "_sampling_interval_min": 10.0,
        }
        table = TransitionTable.build(
            transitions, bandwidth_km=3.0, kernels=KernelConfig.spatial_only()
        )

        restored = decode_artifact(encode_artifact(table))

        assert isinstance(restored, TransitionTable)
        assert restored.kernels == KernelConfig.spatial_only()
        assert restored.step_offset == table.step_offset
        np.testing.assert_array_equal(restored.next_lat, table.next_lat)
        assert restored.spatial_index._tree is not None
        np.testing.assert_allclose(restored.spatial_index._bw, table.spatial_index._bw)

    def test_unsupported_object_is_refused_at_save(self):
        with pytest.raises(TypeError):
            encode_artifact({"x": object()})


class TestPickleIsNeverExecuted:
    def test_a_crafted_pickle_is_refused_and_not_run(self, executed):
        payload = pickle.dumps(_Exploit())

        with pytest.raises(ArtifactFormatError):
            decode_artifact(payload)

        assert executed == []

    def test_a_pickled_object_array_inside_an_npz_is_refused(self, executed, tmp_path):
        arr = np.empty(1, dtype=object)
        arr[0] = _Exploit()
        path = tmp_path / "evil.npz"
        np.savez(path, __tree__=np.array('{"format": "fangorn-artifact/1"}'), a0=arr)

        with pytest.raises(ArtifactFormatError):
            decode_artifact(path.read_bytes())

        assert executed == []

    @pytest.mark.parametrize(
        "root",
        [
            '{"$type": "os.system", "fields": {}}',
            '{"$type": "builtins.eval", "fields": {"x": "1"}}',
            '{"$type": "GaussianKernel", "fields": {"__class__": 1}}',
            '{"$array": 99}',
            '{"$dict": [[[1], 2]]}',
        ],
    )
    def test_a_tree_naming_anything_else_is_refused(self, root, tmp_path):
        path = tmp_path / "evil.npz"
        np.savez(
            path,
            __tree__=np.array(f'{{"format": "fangorn-artifact/1", "root": {root}}}'),
        )

        with pytest.raises(ArtifactFormatError):
            decode_artifact(path.read_bytes())


class FakeProvider:
    async def get(self, workspace_id: str) -> ScopedCredentials:
        return ScopedCredentials(
            workspace_id=workspace_id,
            access_key_id="AKIAWORKSPACE",
            secret_access_key="ws-secret",
        )


@pytest.fixture
def provider():
    reset_workspace_credential_provider(FakeProvider())  # type: ignore[arg-type]
    yield
    reset_workspace_credential_provider()


class TestLoadArtifact:
    async def test_reads_with_the_workspace_credentials(self, provider):
        body = AsyncMock()
        body.read = AsyncMock(return_value=encode_artifact([1, 2]))
        s3 = AsyncMock()
        s3.get_object = AsyncMock(return_value={"Body": body})
        seen: list[dict] = []

        @asynccontextmanager
        async def _client(service, **kwargs):
            seen.append(kwargs)
            yield s3

        with patch("fangorn.heartwood.aws.workspace_credentials.aws_client", _client):
            result = await load_artifact(
                f"s3://bucket/xylem/{WS}/roots-geospatial-spatial-analytics/k.kde.npz",
                WS,
            )

        assert result == [1, 2]
        assert seen[0]["aws_access_key_id"] == "AKIAWORKSPACE"
        s3.get_object.assert_awaited_once_with(
            Bucket="bucket",
            Key=f"xylem/{WS}/roots-geospatial-spatial-analytics/k.kde.npz",
        )

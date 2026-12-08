"""Regression tests: read_dataset normalizes Arrow-backed columns to NumPy.

read_dataset coerces Arrow-backed columns so ``df[col].values`` is a NumPy
ndarray. The spatial-analytics tools feed ``.values`` into NumPy and
``fangorn.roots.geospatial.science`` code (analyze_spatial, kde_grid_bounds,
kernel data); for a pyarrow-backed
column ``.values`` is an ``ArrowExtensionArray``, not an ndarray, so
read_dataset must coerce once at the read boundary.
"""

from __future__ import annotations

import os

import numpy as np
import pandas as pd
import pytest

# The tools package builds a worker config at import time; give it the required
# env before importing the module under test.
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (  # noqa: E402
    _to_numpy_dtypes,
    read_dataset,
)


def _arrow_frame() -> pd.DataFrame:
    """A frame with pyarrow-backed columns, as the parquet reader can return."""
    return pd.DataFrame({
        "latitude": [37.1, 37.9, 38.4],
        "longitude": [-122.5, -121.9, -122.1],
        "mag": [2.1, 5.4, 3.3],
    }).convert_dtypes(dtype_backend="pyarrow")


class TestToNumpyDtypes:
    def test_to_numpy_dtypes_makes_values_numpy(self):
        df = _to_numpy_dtypes(_arrow_frame())
        for col in ("latitude", "longitude", "mag"):
            assert not pd.api.types.is_extension_array_dtype(df[col].dtype)
            arr = df[col].values
            assert isinstance(arr, np.ndarray)
            # The operations the KDE/grid code relies on now work.
            assert arr.max() >= arr.min()

    def test_kde_grid_bounds_works_after_coercion(self):
        """End-to-end: the exact call that failed (kde_grid_bounds on .values)
        succeeds once columns are coerced."""
        from fangorn.roots.geospatial.science.density.grid import kde_grid_bounds

        df = _to_numpy_dtypes(_arrow_frame())
        bounds = kde_grid_bounds(df["latitude"].values, df["longitude"].values)
        assert bounds.min_lat < bounds.max_lat
        assert bounds.min_lon < bounds.max_lon

    def test_numpy_columns_are_left_untouched(self):
        """A plain-NumPy frame passes through unchanged (no needless copy of dtype)."""
        df = pd.DataFrame({"latitude": [1.0, 2.0], "longitude": [3.0, 4.0]})
        out = _to_numpy_dtypes(df)
        assert out["latitude"].dtype == np.dtype("float64")
        assert isinstance(out["latitude"].values, np.ndarray)


class TestReadDatasetCoerces:
    @pytest.mark.asyncio
    async def test_read_dataset_returns_numpy_backed_frame(self):
        """read_dataset must hand tools a NumPy-backed frame regardless of what
        the storage layer returns (here: an Arrow-backed frame)."""
        from unittest.mock import AsyncMock, MagicMock

        storage = MagicMock()
        storage.read_dataset = AsyncMock(return_value=_arrow_frame())

        df = await read_dataset(storage, "s3://bucket/ds.parquet", "ws-1")

        assert not pd.api.types.is_extension_array_dtype(df["latitude"].dtype)
        # The reflex that failed in the trace now works end-to-end.
        assert df["latitude"].values.max() == pytest.approx(38.4)

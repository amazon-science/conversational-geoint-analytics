"""Generate the synthetic WFS test layers as one GeoPackage, deterministically.

Live services make poor test targets for bounded ingest: NOAA's flood-warning
count moved from 1,080 to 751 overnight. These layers have fixed, known counts,
so a test or eval can assert exact numbers ("the Cleveland box holds 4,000").

Layers (all EPSG:4326, each with a unique integer ``objectid`` to sort on):

- ``points_5k``: 5,000 points across the continental US. Under the 10,000-row
  ask threshold, so a query fetches outright.
- ``points_50k``: 50,000 points. ``CLE_COUNT`` of them fall inside ``CLE_BBOX``
  (Cleveland, OH) and none of the rest do, so refining a too-big query to
  Cleveland drops it under the threshold.
- ``polygons_dense_20k``: 20,000 polygons with a heavy-tailed vertex count
  (most ~60, a few thousand), like NOAA hazard outlines: exercises the page
  byte cap, refetches and the call time budget.

Run with:
    uv run python packages/demos/synthetic-wfs/generate.py --out <dir>
"""

import argparse
import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import Point, Polygon

SEED = 20261106
CONUS_BBOX = (-124.7, 24.5, -66.9, 49.4)
# Cleveland, OH. Points drawn for CLE land strictly inside it; every other point
# is drawn outside it, so a CLE-filtered count is exactly CLE_COUNT.
CLE_BBOX = (-81.95, 41.20, -81.45, 41.65)
CLE_COUNT = 4_000
CATEGORIES = ("alpha", "bravo", "charlie", "delta", "echo")
EPOCH = pd.Timestamp("2026-01-01T00:00:00Z")


def _inside(bbox: tuple[float, float, float, float], x: float, y: float) -> bool:
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def _conus_points_outside_cle(rng: np.random.Generator, n: int) -> list[Point]:
    """Uniform CONUS points, redrawn until none falls in the Cleveland box."""
    points: list[Point] = []
    while len(points) < n:
        xs = rng.uniform(CONUS_BBOX[0], CONUS_BBOX[2], n)
        ys = rng.uniform(CONUS_BBOX[1], CONUS_BBOX[3], n)
        points.extend(
            Point(x, y)
            for x, y in zip(xs, ys, strict=True)
            if not _inside(CLE_BBOX, x, y)
        )
    return points[:n]


def _attributes(rng: np.random.Generator, n: int) -> dict[str, object]:
    return {
        "objectid": np.arange(1, n + 1, dtype=np.int64),
        "name": [f"feature-{i:06d}" for i in range(1, n + 1)],
        "category": rng.choice(CATEGORIES, n),
        "value": np.round(rng.gamma(2.0, 10.0, n), 3),
        "observed_at": EPOCH + pd.to_timedelta(rng.integers(0, 300 * 86_400, n), "s"),
    }


def points_5k(rng: np.random.Generator) -> gpd.GeoDataFrame:
    n = 5_000
    geometry = _conus_points_outside_cle(rng, n)
    return gpd.GeoDataFrame(_attributes(rng, n), geometry=geometry, crs="EPSG:4326")


def points_50k(rng: np.random.Generator) -> gpd.GeoDataFrame:
    n = 50_000
    cle = [
        Point(x, y)
        for x, y in zip(
            rng.uniform(CLE_BBOX[0] + 1e-4, CLE_BBOX[2] - 1e-4, CLE_COUNT),
            rng.uniform(CLE_BBOX[1] + 1e-4, CLE_BBOX[3] - 1e-4, CLE_COUNT),
            strict=True,
        )
    ]
    geometry = cle + _conus_points_outside_cle(rng, n - CLE_COUNT)
    order = rng.permutation(n)  # interleave, so CLE is not one contiguous id range
    frame = gpd.GeoDataFrame(
        _attributes(rng, n), geometry=[geometry[i] for i in order], crs="EPSG:4326"
    )
    frame["metro"] = [
        "CLE" if _inside(CLE_BBOX, g.x, g.y) else None for g in frame.geometry
    ]
    return frame


def _ring(rng: np.random.Generator, cx: float, cy: float, vertices: int) -> Polygon:
    radius = rng.uniform(0.05, 0.6)
    angles = np.sort(rng.uniform(0, 2 * math.pi, vertices))
    radii = radius * rng.uniform(0.7, 1.0, vertices)
    coords = [
        (cx + r * math.cos(a), cy + r * math.sin(a))
        for r, a in zip(radii, angles, strict=True)
    ]
    return Polygon(coords)


def polygons_dense_20k(rng: np.random.Generator) -> gpd.GeoDataFrame:
    n = 20_000
    # Heavy tail: median ~60 vertices, 1% in the thousands.
    vertices = np.clip(rng.lognormal(4.1, 0.9, n).astype(int), 8, 6_000)
    centres = _conus_points_outside_cle(rng, n)
    geometry = [
        _ring(rng, c.x, c.y, int(v)) for c, v in zip(centres, vertices, strict=True)
    ]
    frame = gpd.GeoDataFrame(_attributes(rng, n), geometry=geometry, crs="EPSG:4326")
    frame["vertex_count"] = vertices
    return frame


LAYERS = {
    "points_5k": points_5k,
    "points_50k": points_50k,
    "polygons_dense_20k": polygons_dense_20k,
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="Output directory")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / "synthetic.gpkg"
    target.unlink(missing_ok=True)
    rng = np.random.default_rng(SEED)
    for layer, build in LAYERS.items():
        frame = build(rng)
        frame.to_file(target, layer=layer, driver="GPKG")
        print(f"{layer}: {len(frame):,} features")
    print(f"wrote {target} ({target.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()

/**
 * buildHeatSources — what the heatmap style feeds the map, by geometry:
 * points as they are, lines sampled along their length, polygons kept whole.
 */

import {
  HEAT_LINE_STEP_METERS,
  buildHeatSources,
  heatWeight,
} from "@/lib/map/heat-sources";

// ~111.32 km per degree of latitude: 0.1 deg = 11,132 m.
const meridian = (lat0: number, lat1: number, lon = 0) => ({
  type: "LineString",
  coordinates: [[lon, lat0], [lon, lat1]],
});
const sum = (xs: { weight: number }[]) => xs.reduce((s, x) => s + x.weight, 0);

describe("points", () => {
  it("feeds a Point as one sample at its full weight", () => {
    const out = buildHeatSources([{ geometry: { type: "Point", coordinates: [3, 4] }, weight: 2 }]);
    expect(out.points).toEqual([{ position: [3, 4], weight: 2 }]);
    expect(out.featuresDrawn).toBe(1);
  });

  it("feeds every position of a MultiPoint, counted as one feature", () => {
    const out = buildHeatSources([
      { geometry: { type: "MultiPoint", coordinates: [[0, 0], [1, 1], [2, 2]] }, weight: 1 },
    ]);
    expect(out.points).toHaveLength(3);
    expect(out.featuresDrawn).toBe(1);
  });
});

describe("lines", () => {
  it("samples along a line at the fixed spacing, inside the line", () => {
    const out = buildHeatSources([{ geometry: meridian(0, 0.1), weight: 1 }]);
    const expected = Math.round(11_132 / HEAT_LINE_STEP_METERS);

    expect(out.points).toHaveLength(expected);
    const lats = out.points.map((p) => p.position[1]);
    expect(Math.min(...lats)).toBeGreaterThan(0);
    expect(Math.max(...lats)).toBeLessThan(0.1);
    const gaps = lats.slice(1).map((l, i) => (l - lats[i]) * 111_320);
    gaps.forEach((g) => expect(g).toBeCloseTo(11_132 / expected, 0));
  });

  it("gives a track the same density however finely it was digitised", () => {
    const coarse = buildHeatSources([{ geometry: meridian(0, 0.1), weight: 3 }]);
    const fine = buildHeatSources([
      {
        geometry: {
          type: "LineString",
          coordinates: Array.from({ length: 200 }, (_, i) => [0, (0.1 * i) / 199]),
        },
        weight: 3,
      },
    ]);

    expect(sum(fine.points)).toBeCloseTo(sum(coarse.points), 6);
    expect(sum(coarse.points)).toBeCloseTo((3 * 11_132) / HEAT_LINE_STEP_METERS, 6);
  });

  it("walks a long, finely digitised track in one pass", () => {
    // 400k vertices over 40 deg (~4,450 km, ~17,800 samples). Rescanning the
    // segments for every sample is ~3.6 billion steps (seconds); one cursor
    // is ~400k (tens of ms). The time bound sits far between the two.
    const vertices = 400_000;
    const coordinates = Array.from({ length: vertices }, (_, i) => [0, (40 * i) / (vertices - 1)]);
    const started = performance.now();
    const out = buildHeatSources([{ geometry: { type: "LineString", coordinates }, weight: 1 }]);
    const elapsed = performance.now() - started;

    const count = Math.round((40 * 111_320) / HEAT_LINE_STEP_METERS);
    expect(out.points).toHaveLength(count);
    out.points.forEach((p, i) => expect(p.position[1]).toBeCloseTo((40 * (i + 0.5)) / count, 6));
    expect(elapsed).toBeLessThan(1_500);
  });

  it("follows the path around a bend, not the chord", () => {
    const out = buildHeatSources([
      {
        geometry: { type: "LineString", coordinates: [[0, 0], [0.1, 0], [0.1, 0.1]] },
        weight: 1,
      },
    ]);
    const onBothLegs = out.points.some((p) => p.position[1] === 0 || p.position[0] === 0.1);
    expect(onBothLegs).toBe(true);
    expect(out.points.every((p) => p.position[0] === 0.1 || p.position[1] === 0)).toBe(true);
  });

  it("samples every part of a MultiLineString and counts one feature", () => {
    const out = buildHeatSources([
      {
        geometry: {
          type: "MultiLineString",
          coordinates: [[[0, 0], [0, 0.1]], [[1, 0], [1, 0.1]]],
        },
        weight: 1,
      },
    ]);
    expect(out.points).toHaveLength(2 * Math.round(11_132 / HEAT_LINE_STEP_METERS));
    expect(out.featuresDrawn).toBe(1);
  });

  it("stacks weight where tracks overlap", () => {
    const out = buildHeatSources([
      { geometry: meridian(0, 0.1), weight: 1 },
      { geometry: meridian(0, 0.1), weight: 1 },
    ]);
    const atLane = out.points.filter((p) => p.position[0] === 0);
    expect(atLane).toHaveLength(2 * Math.round(11_132 / HEAT_LINE_STEP_METERS));
  });

  it("keeps density when the cap coarsens the spacing", () => {
    const uncapped = buildHeatSources([{ geometry: meridian(0, 1), weight: 1 }]);
    const capped = buildHeatSources([{ geometry: meridian(0, 1), weight: 1 }], 100);

    expect(uncapped.points.length).toBeGreaterThan(400);
    expect(capped.points.length).toBeLessThanOrEqual(101);
    expect(capped.lineStepMeters).toBeGreaterThan(HEAT_LINE_STEP_METERS);
    expect(sum(capped.points)).toBeCloseTo(sum(uncapped.points), 0);
  });

  it("gives every line at least one sample even past the cap", () => {
    const lines = Array.from({ length: 10 }, (_, i) => ({
      geometry: meridian(0, 0.1, i),
      weight: 1,
    }));
    const out = buildHeatSources(lines, 3);
    expect(out.points.length).toBeGreaterThanOrEqual(10);
    expect(out.featuresDrawn).toBe(10);
  });

  it("treats a zero-length line as one point at full weight", () => {
    const out = buildHeatSources([
      { geometry: { type: "LineString", coordinates: [[5, 5], [5, 5]] }, weight: 4 },
    ]);
    expect(out.points).toEqual([{ position: [5, 5], weight: 4 }]);
  });

  it("skips a line with malformed coordinates", () => {
    const out = buildHeatSources([
      { geometry: { type: "LineString", coordinates: [[0, 0], ["x", 1]] }, weight: 1 },
    ]);
    expect(out.points).toEqual([]);
    expect(out.featuresDrawn).toBe(0);
  });
});

describe("polygons and the rest", () => {
  const ring = [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]];

  it("keeps polygons whole for the fill layer", () => {
    const out = buildHeatSources([
      { geometry: { type: "Polygon", coordinates: [ring] }, weight: 2 },
      { geometry: { type: "MultiPolygon", coordinates: [[ring]] }, weight: 1 },
    ]);
    expect(out.points).toEqual([]);
    expect(out.areas.map((a) => [a.geometry.type, a.weight])).toEqual([
      ["Polygon", 2],
      ["MultiPolygon", 1],
    ]);
    expect(out.featuresDrawn).toBe(2);
  });

  it("splits a mixed layer by geometry and counts features, not samples", () => {
    const out = buildHeatSources([
      { geometry: { type: "Point", coordinates: [0, 0] }, weight: 1 },
      { geometry: meridian(0, 0.1), weight: 1 },
      { geometry: { type: "Polygon", coordinates: [ring] }, weight: 1 },
      { geometry: null, weight: 1 },
      { geometry: { type: "GeometryCollection", coordinates: [] }, weight: 1 },
    ]);
    expect(out.points.length).toBe(1 + Math.round(11_132 / HEAT_LINE_STEP_METERS));
    expect(out.areas).toHaveLength(1);
    expect(out.featuresDrawn).toBe(3);
  });

  it("skips a polygon with no usable ring", () => {
    const out = buildHeatSources([{ geometry: { type: "Polygon", coordinates: [] }, weight: 1 }]);
    expect(out.areas).toEqual([]);
    expect(out.featuresDrawn).toBe(0);
  });
});

describe("heatWeight", () => {
  it("reads the chosen field for every geometry", () => {
    expect(heatWeight({ depth: 4 }, "depth", "Point")).toBe(4);
    expect(heatWeight({ depth: 4 }, "depth", "LineString")).toBe(4);
    expect(heatWeight({ depth: 4 }, "depth", "Polygon")).toBe(4);
  });

  it("falls back to well-known columns for points only", () => {
    expect(heatWeight({ speed: 7, count: 2 }, null, "Point")).toBe(7);
    expect(heatWeight({ magnitude: 3 }, null, "MultiPoint")).toBe(3);
    expect(heatWeight({ speed: 7 }, null, "LineString")).toBe(1);
    expect(heatWeight({ speed: 7 }, null, "MultiPolygon")).toBe(1);
    expect(heatWeight({}, null, "Point")).toBe(1);
    expect(heatWeight(null, null)).toBe(1);
  });

  it("counts a missing or non-numeric value as 1 and never goes negative", () => {
    expect(heatWeight({ depth: "deep" }, "depth", "Point")).toBe(1);
    expect(heatWeight({}, "depth", "Point")).toBe(1);
    expect(heatWeight({ depth: -5 }, "depth", "Polygon")).toBe(0);
  });
});

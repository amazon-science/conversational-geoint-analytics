/**
 * featureCentroid — the one point a feature reduces to, for every GeoJSON
 * geometry type the map can hold.
 */

import { featureCentroid } from "@/lib/map/feature-centroid";

describe("featureCentroid", () => {
  it("returns a Point as itself", () => {
    expect(featureCentroid({ type: "Point", coordinates: [-77, 38.9] })).toEqual([-77, 38.9]);
  });

  it("averages MultiPoint and LineString vertices", () => {
    expect(featureCentroid({ type: "MultiPoint", coordinates: [[0, 0], [4, 2]] })).toEqual([2, 1]);
    expect(featureCentroid({ type: "LineString", coordinates: [[0, 0], [2, 2], [4, 4]] })).toEqual([2, 2]);
  });

  it("averages every vertex of a MultiLineString", () => {
    expect(
      featureCentroid({ type: "MultiLineString", coordinates: [[[0, 0], [2, 0]], [[4, 0], [6, 0]]] }),
    ).toEqual([3, 0]);
  });

  it("uses the outer ring of a Polygon, not its holes", () => {
    const ring = [[0, 0], [4, 0], [4, 4], [0, 4]];
    const hole = [[100, 100], [101, 100], [101, 101]];
    expect(featureCentroid({ type: "Polygon", coordinates: [ring, hole] })).toEqual([2, 2]);
  });

  it("averages the outer rings of every part of a MultiPolygon", () => {
    const island = [[0, 0], [2, 0], [2, 2], [0, 2]];
    const mainland = [[10, 10], [14, 10], [14, 14], [10, 14]];
    expect(
      featureCentroid({ type: "MultiPolygon", coordinates: [[island], [mainland]] }),
    ).toEqual([6.5, 6.5]);
  });

  it("counts a closed ring's repeated first vertex once", () => {
    const closed = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]];
    expect(featureCentroid({ type: "Polygon", coordinates: [closed] })).toEqual([2, 2]);
    expect(featureCentroid({ type: "MultiPolygon", coordinates: [[closed]] })).toEqual([2, 2]);
  });

  it("counts each closed ring's closing vertex once across MultiPolygon parts", () => {
    const a = [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]];
    const b = [[10, 10], [14, 10], [14, 14], [10, 14], [10, 10]];
    expect(featureCentroid({ type: "MultiPolygon", coordinates: [[a], [b]] })).toEqual([6.5, 6.5]);
  });

  it("returns null for missing, empty, unknown or malformed geometry", () => {
    expect(featureCentroid(null)).toBeNull();
    expect(featureCentroid(undefined)).toBeNull();
    expect(featureCentroid({ type: "Point" })).toBeNull();
    expect(featureCentroid({ type: "LineString", coordinates: [] })).toBeNull();
    expect(featureCentroid({ type: "Polygon", coordinates: [] })).toBeNull();
    expect(featureCentroid({ type: "MultiPolygon", coordinates: [] })).toBeNull();
    expect(featureCentroid({ type: "GeometryCollection", coordinates: [[0, 0]] })).toBeNull();
    expect(featureCentroid({ type: "Point", coordinates: [NaN, 1] })).toBeNull();
    expect(featureCentroid({ type: "LineString", coordinates: [[0, 0], ["x", 1]] })).toBeNull();
  });
});

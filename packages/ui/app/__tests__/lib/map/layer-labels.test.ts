import { buildLayerLabels, labelAnchor } from "@/lib/map/layer-labels";
import type { GeoJSONFeatureCollection } from "@fangorn/core";

type Feature = GeoJSONFeatureCollection["features"][number];

function feature(geometry: unknown, properties: Record<string, unknown>): Feature {
  return { type: "Feature", geometry, properties } as unknown as Feature;
}

describe("labelAnchor", () => {
  it("anchors points, lines and polygons", () => {
    expect(labelAnchor({ type: "Point", coordinates: [1, 2] } as never)).toEqual([1, 2]);
    expect(
      labelAnchor({ type: "LineString", coordinates: [[0, 0], [1, 1], [2, 2]] } as never),
    ).toEqual([1, 1]);
    expect(
      labelAnchor({ type: "Polygon", coordinates: [[[0, 0], [2, 0], [2, 2], [0, 2]]] } as never),
    ).toEqual([1, 1]);
    expect(
      labelAnchor({ type: "MultiLineString", coordinates: [[[0, 0], [4, 4]]] } as never),
    ).toEqual([4, 4]);
  });

  it("returns null for missing geometry", () => {
    expect(labelAnchor(null)).toBeNull();
    expect(labelAnchor({ type: "LineString", coordinates: [] } as never)).toBeNull();
  });
});

describe("buildLayerLabels", () => {
  const features = [
    feature({ type: "Point", coordinates: [0, 0] }, { mmsi: 123 }),
    feature({ type: "Point", coordinates: [1, 1] }, { mmsi: null }),
    feature({ type: "Point", coordinates: [2, 2] }, { mmsi: "" }),
    feature(null, { mmsi: 456 }),
    feature({ type: "Point", coordinates: [3, 3] }, { mmsi: "789" }),
  ];

  it("labels features with a value, as text", () => {
    expect(buildLayerLabels(features, "mmsi")).toEqual([
      { position: [0, 0], text: "123" },
      { position: [3, 3], text: "789" },
    ]);
  });

  it("caps the number of labels", () => {
    expect(buildLayerLabels(features, "mmsi", 1)).toHaveLength(1);
  });
});

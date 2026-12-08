/**
 * Text labels for a map layer's features: one anchor per feature,
 * taken from a column the user or agent picked (e.g. an MMSI or a name).
 */

import type { GeoJSONFeatureCollection } from "@fangorn/core";

/** Beyond this many labels the map is unreadable and TextLayer slows down. */
export const MAX_LAYER_LABELS = 2_000;

export interface LayerLabel {
  position: [number, number];
  text: string;
}

type Feature = GeoJSONFeatureCollection["features"][number];

function mean(coords: number[][]): [number, number] | null {
  if (!coords.length) return null;
  let lon = 0;
  let lat = 0;
  for (const c of coords) {
    lon += c[0];
    lat += c[1];
  }
  return [lon / coords.length, lat / coords.length];
}

/**
 * Where a feature's label sits: the point itself, a line's middle vertex
 * (so it lands ON the line), or a polygon's outer-ring mean. Multi-part
 * geometries use their first part.
 */
export function labelAnchor(geometry: Feature["geometry"] | null | undefined): [number, number] | null {
  const g = geometry as { type?: string; coordinates?: unknown } | null | undefined;
  if (!g?.coordinates) return null;
  switch (g.type) {
    case "Point": {
      const c = g.coordinates as number[];
      return [c[0], c[1]];
    }
    case "MultiPoint":
    case "LineString": {
      const coords = g.coordinates as number[][];
      if (!coords.length) return null;
      const mid = coords[Math.floor(coords.length / 2)];
      return [mid[0], mid[1]];
    }
    case "MultiLineString":
      return labelAnchor({ type: "LineString", coordinates: (g.coordinates as number[][][])[0] ?? [] } as Feature["geometry"]);
    case "Polygon":
      return mean((g.coordinates as number[][][])[0] ?? []);
    case "MultiPolygon":
      return mean(((g.coordinates as number[][][][])[0] ?? [])[0] ?? []);
    default:
      return null;
  }
}

/** Label anchors and text for the features that have a value in `labelField`. */
export function buildLayerLabels(
  features: Feature[],
  labelField: string,
  max: number = MAX_LAYER_LABELS,
): LayerLabel[] {
  const labels: LayerLabel[] = [];
  for (const f of features) {
    if (labels.length >= max) break;
    const value = (f.properties ?? {})[labelField];
    if (value === null || value === undefined || value === "") continue;
    const position = labelAnchor(f.geometry);
    if (!position || !Number.isFinite(position[0]) || !Number.isFinite(position[1])) continue;
    labels.push({ position, text: String(value) });
  }
  return labels;
}

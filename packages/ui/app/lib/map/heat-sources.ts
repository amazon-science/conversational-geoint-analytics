/**
 * What the `heatmap` style feeds the map, by geometry.
 *
 * - Point / MultiPoint: one sample per position at the feature's full weight
 *   (raw pings: each ping is one event).
 * - LineString / MultiLineString: samples spaced along the line so tracks that
 *   overlap pile up density along the shared lane ("overlap heat").
 * - Polygon / MultiPolygon: kept whole, drawn as translucent additive fills so
 *   overlapping areas get hotter (see `map-viewport.tsx`).
 *
 * Pure: no React and no deck.gl, so the rules are tested directly.
 */

import { featureCentroid } from "./feature-centroid";

/** Metres between samples along a line, before the cap raises it. */
export const HEAT_LINE_STEP_METERS = 250;

/** Most samples a layer's lines may produce. */
export const HEAT_MAX_LINE_SAMPLES = 200_000;

const METERS_PER_DEGREE = 111_320;

type Position = [number, number];
type Geometry = { type?: string; coordinates?: unknown } | null | undefined;

/** One weighted point fed to deck.gl's HeatmapLayer. */
export interface HeatPoint {
  position: Position;
  weight: number;
}

/** A polygon feature kept whole, with the weight that scales its fill. */
export interface HeatArea {
  geometry: { type: "Polygon" | "MultiPolygon"; coordinates: unknown };
  weight: number;
}

/** A feature's geometry and its weight, as the heatmap reads them. */
export interface HeatInput {
  geometry: Geometry;
  weight: number;
}

export interface HeatSources {
  /** Samples for the HeatmapLayer: points, and points along lines. */
  points: HeatPoint[];
  /** Polygons for the additive fill layer. */
  areas: HeatArea[];
  /** Features that contribute something to either; the layer's drawn count. */
  featuresDrawn: number;
  /** Distance between samples along lines after the cap, in metres. */
  lineStepMeters: number;
}

/**
 * The weight a feature contributes.
 *
 * With a `weightField` every geometry reads it. Without one, points fall back
 * to the first of a few well-known columns (the heatmap's long-standing
 * default) and lines and polygons weigh 1: a "traffic density" heatmap of
 * tracks must count tracks, not silently weight them by a `speed` column.
 *
 * @param props - The feature's properties.
 * @param weightField - The column the agent chose, if any.
 * @param geometryType - The feature's GeoJSON geometry type.
 * @returns A finite number of at least 0; a missing or non-numeric value counts as 1.
 */
export function heatWeight(
  props: Record<string, unknown> | null | undefined,
  weightField: string | null | undefined,
  geometryType?: string,
): number {
  const p = props ?? {};
  const isPoint = geometryType === "Point" || geometryType === "MultiPoint";
  const raw = weightField
    ? Number(p[weightField] ?? 1)
    : isPoint
      ? Number(p.capacity ?? p.speed ?? p.magnitude ?? p.value ?? p.count ?? p.weight ?? 1)
      : 1;
  return Number.isFinite(raw) ? Math.max(raw, 0) : 1;
}

function asPosition(p: unknown): Position | null {
  if (!Array.isArray(p) || !Number.isFinite(p[0]) || !Number.isFinite(p[1])) return null;
  return [p[0] as number, p[1] as number];
}

/** A line's valid positions, or null when any is malformed. */
function asLine(coords: unknown): Position[] | null {
  if (!Array.isArray(coords) || coords.length === 0) return null;
  const line: Position[] = [];
  for (const c of coords) {
    const p = asPosition(c);
    if (!p) return null;
    line.push(p);
  }
  return line;
}

/** Ground length of a segment in metres (equirectangular, fine at lane scale). */
function segmentMeters(a: Position, b: Position): number {
  const midLat = ((a[1] + b[1]) / 2) * (Math.PI / 180);
  const dx = (b[0] - a[0]) * Math.cos(midLat);
  const dy = b[1] - a[1];
  return Math.hypot(dx, dy) * METERS_PER_DEGREE;
}

function lineMeters(line: Position[]): number {
  let total = 0;
  for (let i = 1; i < line.length; i++) total += segmentMeters(line[i - 1], line[i]);
  return total;
}

/**
 * Samples along one line, one per equal slice of its length.
 *
 * The weight is a rate: each sample carries `weight * slice / HEAT_LINE_STEP_METERS`.
 * Density along a track is then `weight` per step whatever the spacing, so how
 * finely a track was digitised (vertex count) or how the cap coarsened the
 * spacing never changes it, and tracks of different length are equally hot per
 * metre. Where tracks overlap their samples sum. A zero-length line is one
 * point at its full weight.
 */
function sampleLine(line: Position[], weight: number, step: number): HeatPoint[] {
  const segments = line.slice(1).map((p, i) => segmentMeters(line[i], p));
  const length = segments.reduce((s, v) => s + v, 0);
  if (line.length < 2 || length === 0) return [{ position: line[0], weight }];
  const count = Math.max(1, Math.round(length / step));
  const slice = length / count;
  const sampleWeight = (weight * slice) / HEAT_LINE_STEP_METERS;
  const samples: HeatPoint[] = [];
  // Sample distances only increase, so one cursor walks the segments once:
  // O(samples + vertices), not O(samples x vertices), for long digitised tracks.
  let seg = 0;
  let segStart = 0;
  for (let i = 0; i < count; i++) {
    const distance = (i + 0.5) * slice;
    while (seg < segments.length - 1 && distance > segStart + segments[seg]) {
      segStart += segments[seg];
      seg++;
    }
    const length = segments[seg];
    const t = length > 0 ? Math.min((distance - segStart) / length, 1) : 0;
    const [a, b] = [line[seg], line[seg + 1]];
    samples.push({
      position: [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t],
      weight: sampleWeight,
    });
  }
  return samples;
}

function linesOf(geometry: NonNullable<Geometry>): Position[][] {
  const parts =
    geometry.type === "LineString"
      ? [geometry.coordinates]
      : ((geometry.coordinates as unknown[] | undefined) ?? []);
  return parts.map(asLine).filter((l): l is Position[] => l !== null);
}

/**
 * Split features into what the heatmap draws, by geometry.
 *
 * Past `maxLineSamples` the spacing along lines grows (never below
 * `HEAT_LINE_STEP_METERS`) so the layer stays inside the cap; each sample's
 * weight grows with it, so density is unchanged and only the resolution drops.
 * Every line still gets at least one sample, so the total can exceed the cap by
 * at most one sample per line.
 *
 * @param inputs - Features with their weights.
 * @param maxLineSamples - Cap on samples along lines.
 * @returns The samples, the polygons, and how many features contributed.
 */
export function buildHeatSources(
  inputs: HeatInput[],
  maxLineSamples: number = HEAT_MAX_LINE_SAMPLES,
): HeatSources {
  const points: HeatPoint[] = [];
  const areas: HeatArea[] = [];
  const lineFeatures: { lines: Position[][]; weight: number }[] = [];
  let featuresDrawn = 0;
  let totalLineMeters = 0;

  for (const { geometry, weight } of inputs) {
    const type = geometry?.type;
    if (!geometry || !Array.isArray(geometry.coordinates)) continue;
    if (type === "Point") {
      const p = asPosition(geometry.coordinates);
      if (p) {
        points.push({ position: p, weight });
        featuresDrawn++;
      }
    } else if (type === "MultiPoint") {
      const positions = geometry.coordinates.map(asPosition).filter((p): p is Position => !!p);
      for (const position of positions) points.push({ position, weight });
      if (positions.length) featuresDrawn++;
    } else if (type === "LineString" || type === "MultiLineString") {
      const lines = linesOf(geometry);
      if (!lines.length) continue;
      lineFeatures.push({ lines, weight });
      totalLineMeters += lines.reduce((s, l) => s + lineMeters(l), 0);
      featuresDrawn++;
    } else if (type === "Polygon" || type === "MultiPolygon") {
      if (!featureCentroid(geometry)) continue;
      areas.push({
        geometry: { type, coordinates: geometry.coordinates },
        weight,
      });
      featuresDrawn++;
    }
  }

  const lineStepMeters = Math.max(HEAT_LINE_STEP_METERS, totalLineMeters / maxLineSamples);
  for (const { lines, weight } of lineFeatures) {
    for (const line of lines) {
      for (const sample of sampleLine(line, weight, lineStepMeters)) points.push(sample);
    }
  }
  return { points, areas, featuresDrawn, lineStepMeters };
}

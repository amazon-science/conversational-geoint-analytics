/**
 * Where a GeoJSON feature sits as a single point.
 *
 * One definition for where the map viewport places a feature when it needs a
 * single point: the spatial-extent filter, and whether a polygon is drawable.
 */

type Position = number[];

/** Mean of a list of positions, or null when it is empty or malformed. */
function meanOf(positions: unknown): [number, number] | null {
  if (!Array.isArray(positions) || positions.length === 0) return null;
  let lon = 0;
  let lat = 0;
  for (const p of positions as Position[]) {
    if (!Array.isArray(p) || !Number.isFinite(p[0]) || !Number.isFinite(p[1])) return null;
    lon += p[0];
    lat += p[1];
  }
  return [lon / positions.length, lat / positions.length];
}

/**
 * A ring without its closing position. A GeoJSON ring repeats its first
 * position last; counting both would pull the mean toward that corner.
 */
function openRing(ring: unknown): unknown[] {
  if (!Array.isArray(ring)) return [];
  const first = ring[0];
  const last = ring[ring.length - 1];
  return ring.length > 1 &&
    Array.isArray(first) &&
    Array.isArray(last) &&
    first[0] === last[0] &&
    first[1] === last[1]
    ? ring.slice(0, -1)
    : ring;
}

/**
 * Reduce a geometry to one `[longitude, latitude]` point.
 *
 * A Point is itself; MultiPoint and LineString use the mean of their vertices;
 * MultiLineString the mean of all vertices; Polygon the mean of its outer
 * ring; MultiPolygon the mean of the outer rings of every part. Each ring's
 * closing vertex is counted once.
 *
 * @param geometry - A GeoJSON geometry (or null for a feature without one).
 * @returns The point, or null when there are no usable coordinates.
 */
export function featureCentroid(
  geometry: { type?: string; coordinates?: unknown } | null | undefined,
): [number, number] | null {
  const coords = geometry?.coordinates;
  if (!geometry || !Array.isArray(coords)) return null;
  switch (geometry.type) {
    case "Point":
      return Number.isFinite(coords[0]) && Number.isFinite(coords[1])
        ? [coords[0] as number, coords[1] as number]
        : null;
    case "MultiPoint":
    case "LineString":
      return meanOf(coords);
    case "MultiLineString":
      return meanOf((coords as Position[][]).flat());
    case "Polygon":
      return meanOf(openRing(coords[0]));
    case "MultiPolygon":
      return meanOf((coords as unknown[][][]).flatMap((part) => openRing(part?.[0])));
    default:
      return null;
  }
}

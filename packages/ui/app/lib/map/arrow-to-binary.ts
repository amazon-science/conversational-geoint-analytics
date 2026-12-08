import { tableFromIPC } from "apache-arrow";
import { buildCategoryColorScale, type CategoryColorScale } from "./category-colors";

/**
 * Binary point data formatted for direct GPU upload via deck.gl binary attributes.
 * Positions and colors are typed arrays — no accessor overhead.
 */
export interface BinaryPointData {
    /** Interleaved [lon0, lat0, lon1, lat1, ...] */
    positions: Float32Array;
    /** RGBA per feature [r0, g0, b0, a0, r1, ...] */
    colors: Uint8Array;
    /** Temporal epoch values (normalized seconds-since-min) for DataFilterExtension */
    filterValues: Float32Array;
    /** Feature IDs for picking */
    featureIds: string[];
    /** Number of features */
    length: number;
    /** Min temporal epoch (ms) for filter range conversion */
    temporalMinMs: number;
    /** Max temporal epoch (ms) for filter range conversion */
    temporalMaxMs: number;
    /** Set when the points are colored by a column: the colors' legend. */
    colorScale?: CategoryColorScale;
}

/**
 * Geometry types accepted by the binary point path. Only single points are
 * renderable as a ScatterplotLayer position — MultiPoint, lines, and polygons
 * must stay on the GeoJSON path even though the backend gives them centroids.
 */
const POINT_TYPES = new Set(["POINT", "ST_POINT"]);

function isPointType(value: unknown): boolean {
    if (typeof value !== "string") return false;
    return POINT_TYPES.has(value.toUpperCase());
}

function isValidLon(v: unknown): v is number {
    return typeof v === "number" && Number.isFinite(v) && v >= -180 && v <= 180;
}

function isValidLat(v: unknown): v is number {
    return typeof v === "number" && Number.isFinite(v) && v >= -90 && v <= 90;
}

/**
 * Decode an Arrow IPC buffer (from the /data/arrow endpoint) into typed arrays
 * that deck.gl ScatterplotLayer can consume as binary attributes.
 *
 * The backend extracts __longitude/__latitude from geometry centroids, tags
 * each row with __geometry_type, and keeps the full geometry in
 * __geometry_json for polygon/line fallback.
 *
 * Returns `null` — meaning "reject the binary path, render the already-loaded
 * GeoJSON instead" — unless EVERY row:
 * - has geometry type `Point` (a missing `__geometry_type` column, as emitted
 *   by older servers, is treated as unknown and rejected);
 * - has both `__longitude` and `__latitude` columns;
 * - has numeric, finite coordinate values;
 * - has longitude in [-180, 180] and latitude in [-90, 90].
 *
 * Arrow decode/schema failures are caught here and also return `null` so a
 * malformed or incompatible buffer can never crash the map or paint polygons
 * as zero-filled points.
 */
export function arrowToBinaryPoints(
    buffer: ArrayBuffer,
    temporalField: string | null,
    baseColor: [number, number, number, number],
    colorField?: string,
): BinaryPointData | null {
    try {
        return decodeBinaryPoints(buffer, temporalField, baseColor, colorField);
    } catch (e) {
        console.warn(
            "arrowToBinaryPoints: Arrow decode failed, falling back to GeoJSON",
            e,
        );
        return null;
    }
}

function decodeBinaryPoints(
    buffer: ArrayBuffer,
    temporalField: string | null,
    baseColor: [number, number, number, number],
    colorField?: string,
): BinaryPointData | null {
    const table = tableFromIPC(buffer);
    const length = table.numRows;

    const lonCol = table.getChild("__longitude");
    const latCol = table.getChild("__latitude");
    const typeCol = table.getChild("__geometry_type");

    // Both coordinate columns are required; a server that produced no
    // centroid columns cannot feed the binary point path.
    if (!lonCol || !latCol) return null;

    // Older servers omit __geometry_type — geometry kind is unknown, so the
    // rows cannot be proven to be points. Fall back to GeoJSON.
    if (!typeCol) return null;

    // Build interleaved position array, validating every row.
    const positions = new Float32Array(length * 2);
    for (let i = 0; i < length; i++) {
        if (!isPointType(typeCol.get(i))) return null;
        const rawLon = lonCol.get(i);
        const rawLat = latCol.get(i);
        const lon = typeof rawLon === "bigint" ? Number(rawLon) : rawLon;
        const lat = typeof rawLat === "bigint" ? Number(rawLat) : rawLat;
        if (!isValidLon(lon) || !isValidLat(lat)) return null;
        positions[i * 2] = lon;
        positions[i * 2 + 1] = lat;
    }

    // Colored by a column: one color per value. A column the table lacks
    // reads as all-missing, which the legend shows rather than hiding.
    let colorScale: CategoryColorScale | undefined;
    let rowValues: unknown[] | undefined;
    if (colorField) {
        const col = table.getChild(colorField);
        rowValues = new Array(length);
        for (let i = 0; i < length; i++) rowValues[i] = col ? col.get(i) : null;
        colorScale = buildCategoryColorScale(colorField, rowValues);
    }

    const colors = new Uint8Array(length * 4);
    for (let i = 0; i < length; i++) {
        const c = colorScale && rowValues ? colorScale.colorOf(rowValues[i]) : baseColor;
        colors[i * 4] = c[0];
        colors[i * 4 + 1] = c[1];
        colors[i * 4 + 2] = c[2];
        colors[i * 4 + 3] = c[3];
    }

    // Precompute temporal filter values (normalized seconds-since-min)
    const filterValues = new Float32Array(length);
    let temporalMinMs = 0;
    let temporalMaxMs = 0;

    if (temporalField) {
        const col = table.getChild(temporalField);
        if (col) {
            // First pass: find min/max
            const rawMs = new Float64Array(length);
            let minMs = Infinity;
            let maxMs = -Infinity;
            for (let i = 0; i < length; i++) {
                const v = col.get(i);
                let ms: number;
                if (v instanceof Date) {
                    ms = v.getTime();
                } else if (typeof v === "number" || typeof v === "bigint") {
                    const n = Number(v);
                    ms = n < 1e12 ? n * 1000 : n;
                } else if (v != null) {
                    const d = new Date(String(v));
                    ms = isNaN(d.getTime()) ? NaN : d.getTime();
                } else {
                    ms = NaN;
                }
                rawMs[i] = ms;
                if (!isNaN(ms)) {
                    if (ms < minMs) minMs = ms;
                    if (ms > maxMs) maxMs = ms;
                }
            }

            if (isFinite(minMs)) {
                temporalMinMs = minMs;
                temporalMaxMs = maxMs;
                // Second pass: normalize to seconds-since-min
                for (let i = 0; i < length; i++) {
                    filterValues[i] = isNaN(rawMs[i]) ? 0 : (rawMs[i] - minMs) / 1000;
                }
            }
        }
    }

    // Extract feature IDs for picking
    const idCol = table.getChild("id") ?? table.getChild("__id");
    const featureIds: string[] = new Array(length);
    for (let i = 0; i < length; i++) {
        featureIds[i] = idCol ? String(idCol.get(i)) : `f-${i}`;
    }

    return {
        positions,
        colors,
        filterValues,
        featureIds,
        length,
        temporalMinMs,
        temporalMaxMs,
        ...(colorScale ? { colorScale } : {}),
    };
}

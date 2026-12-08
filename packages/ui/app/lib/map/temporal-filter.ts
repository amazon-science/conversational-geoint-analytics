import type { GeoJSONFeatureCollection } from "@fangorn/core";

/**
 * Precompute a Float32Array of epoch-millisecond values for a temporal field.
 * Runs once per data load — not per frame. The resulting array is passed to
 * DataFilterExtension's getFilterValue as a binary attribute, enabling
 * GPU-side temporal filtering with zero JS overhead during time-scrub.
 *
 * Note: Float32 has ~7 decimal digits of precision. For epoch-ms values in
 * the 2020s (~1.7e12), this gives ~100ms resolution — sufficient for
 * time-slider filtering. We normalize to seconds-since-min to preserve
 * sub-second precision when the time range is narrow.
 */
export function precomputeTemporalValues(
    features: GeoJSONFeatureCollection["features"],
    temporalField: string | null,
): { values: Float32Array; minMs: number; maxMs: number } {
    const values = new Float32Array(features.length);

    if (!temporalField) {
        return { values, minMs: 0, maxMs: 0 };
    }

    // First pass: parse timestamps to epoch-ms
    const rawMs = new Float64Array(features.length);
    let minMs = Infinity;
    let maxMs = -Infinity;

    for (let i = 0; i < features.length; i++) {
        const raw = features[i].properties?.[temporalField];
        if (!raw && raw !== 0) {
            rawMs[i] = NaN;
            continue;
        }
        const d = new Date(String(raw));
        if (!isNaN(d.getTime())) {
            rawMs[i] = d.getTime();
        } else {
            const num = Number(raw);
            if (!isNaN(num)) {
                rawMs[i] = num < 1e12 ? num * 1000 : num;
            } else {
                rawMs[i] = NaN;
            }
        }
        if (!isNaN(rawMs[i])) {
            if (rawMs[i] < minMs) minMs = rawMs[i];
            if (rawMs[i] > maxMs) maxMs = rawMs[i];
        }
    }

    if (!isFinite(minMs)) {
        return { values, minMs: 0, maxMs: 0 };
    }

    // Second pass: normalize to seconds-since-min for Float32 precision
    for (let i = 0; i < features.length; i++) {
        if (isNaN(rawMs[i])) {
            // Features without temporal data get placed at minMs (always visible
            // unless the range explicitly excludes the start)
            values[i] = 0;
        } else {
            values[i] = (rawMs[i] - minMs) / 1000;
        }
    }

    return { values, minMs, maxMs };
}

/**
 * Convert an ISO string temporal range to the normalized float range
 * that matches precomputeTemporalValues output.
 */
export function toFilterRange(
    temporalRange: [string, string] | null,
    minMs: number,
): [number, number] | null {
    if (!temporalRange) return null;
    const startMs = new Date(temporalRange[0]).getTime();
    const endMs = new Date(temporalRange[1]).getTime();
    return [(startMs - minMs) / 1000, (endMs - minMs) / 1000];
}

/**
 * Contract under test (lib/map/temporal-filter.ts):
 *
 * precomputeTemporalValues(features, temporalField)
 *   -> { values: Float32Array; minMs: number; maxMs: number }
 *   - values.length === features.length always.
 *   - If temporalField is null, returns all-zero values with minMs=0, maxMs=0.
 *   - For each feature, reads properties[temporalField]:
 *       * values are stringified and Date-parsed first (ISO strings etc.)
 *       * values Date can't parse but that are numeric are treated as
 *         epoch seconds when < 1e12 (multiplied by 1000), otherwise as
 *         epoch ms already
 *       * missing/null/unparsable values -> no timestamp (placed at the
 *         minimum, i.e. normalized value 0), and they do not affect
 *         minMs/maxMs
 *       * the numeric value 0 is a valid timestamp (not treated as missing)
 *   - minMs/maxMs are the min/max parsed epoch-ms across features with
 *     valid timestamps.
 *   - values[i] is normalized to SECONDS since minMs:
 *     (parsedMs - minMs) / 1000.
 *   - If no feature has a valid timestamp, returns all-zero values with
 *     minMs=0, maxMs=0.
 *
 * toFilterRange(temporalRange, minMs) -> [number, number] | null
 *   - null range -> null.
 *   - Otherwise parses the two ISO strings and returns
 *     [(startMs - minMs)/1000, (endMs - minMs)/1000], matching the
 *     normalization of precomputeTemporalValues so the pair can be used
 *     together for GPU-side filtering.
 */
import {
    precomputeTemporalValues,
    toFilterRange,
} from "@/lib/map/temporal-filter";

type Feature = {
    type: "Feature";
    geometry: { type: "Point"; coordinates: [number, number] };
    properties: Record<string, unknown> | null;
};

function feat(properties: Record<string, unknown> | null): Feature {
    return {
        type: "Feature",
        geometry: { type: "Point", coordinates: [0, 0] },
        properties,
    };
}

const asFeatures = (fs: Feature[]) =>
    fs as unknown as Parameters<typeof precomputeTemporalValues>[0];

describe("precomputeTemporalValues", () => {
    it("returns zeroed values and zero range when temporalField is null", () => {
        const features = asFeatures([
            feat({ ts: "2024-01-01T00:00:00Z" }),
            feat({ ts: "2024-01-02T00:00:00Z" }),
        ]);
        const result = precomputeTemporalValues(features, null);
        expect(result.minMs).toBe(0);
        expect(result.maxMs).toBe(0);
        expect(result.values).toHaveLength(2);
        expect(Array.from(result.values)).toEqual([0, 0]);
    });

    it("handles an empty feature list", () => {
        const result = precomputeTemporalValues(asFeatures([]), "ts");
        expect(result.values).toHaveLength(0);
        expect(result.minMs).toBe(0);
        expect(result.maxMs).toBe(0);
    });

    it("parses ISO timestamps, computes min/max, and normalizes to seconds-since-min", () => {
        const t0 = Date.parse("2024-06-01T00:00:00Z");
        const t1 = Date.parse("2024-06-01T00:01:30Z"); // +90s
        const t2 = Date.parse("2024-06-01T01:00:00Z"); // +3600s
        const features = asFeatures([
            feat({ ts: "2024-06-01T00:01:30Z" }),
            feat({ ts: "2024-06-01T00:00:00Z" }),
            feat({ ts: "2024-06-01T01:00:00Z" }),
        ]);

        const { values, minMs, maxMs } = precomputeTemporalValues(
            features,
            "ts",
        );
        expect(minMs).toBe(t0);
        expect(maxMs).toBe(t2);
        expect(values[0]).toBeCloseTo((t1 - t0) / 1000, 5);
        expect(values[1]).toBe(0);
        expect(values[2]).toBeCloseTo((t2 - t0) / 1000, 5);
    });

    it("treats numeric values below 1e12 as epoch seconds", () => {
        // 1_700_000_000 s and 1_700_003_600 s (one hour apart)
        const features = asFeatures([
            feat({ ts: 1_700_000_000 }),
            feat({ ts: 1_700_003_600 }),
        ]);
        const { values, minMs, maxMs } = precomputeTemporalValues(
            features,
            "ts",
        );
        expect(minMs).toBe(1_700_000_000_000);
        expect(maxMs).toBe(1_700_003_600_000);
        expect(values[0]).toBe(0);
        expect(values[1]).toBeCloseTo(3600, 3);
    });

    it("treats numeric values at or above 1e12 as epoch milliseconds", () => {
        const features = asFeatures([
            feat({ ts: 1_700_000_000_000 }),
            feat({ ts: 1_700_000_060_000 }),
        ]);
        const { values, minMs, maxMs } = precomputeTemporalValues(
            features,
            "ts",
        );
        expect(minMs).toBe(1_700_000_000_000);
        expect(maxMs).toBe(1_700_000_060_000);
        expect(values[0]).toBe(0);
        expect(values[1]).toBeCloseTo(60, 3);
    });

    it("treats exactly 1e12 as epoch milliseconds (boundary is strict <)", () => {
        // 1e12 ms = 2001-09-09; if the boundary were <=, this would be
        // misread as seconds and become 1e15 ms (year 33658).
        const features = asFeatures([feat({ ts: 1e12 })]);
        const { minMs, maxMs } = precomputeTemporalValues(features, "ts");
        expect(minMs).toBe(1e12);
        expect(maxMs).toBe(1e12);
    });

    it("places features with missing or unparsable timestamps at the minimum without affecting min/max", () => {
        const t0 = Date.parse("2024-06-01T00:00:00Z");
        const t1 = Date.parse("2024-06-01T00:10:00Z");
        const features = asFeatures([
            feat({ ts: "2024-06-01T00:10:00Z" }),
            feat({ ts: null }), // missing value
            feat({}), // field absent
            feat(null), // properties null
            feat({ ts: "not a date at all %%%" }), // unparsable
            feat({ ts: "2024-06-01T00:00:00Z" }),
        ]);
        const { values, minMs, maxMs } = precomputeTemporalValues(
            features,
            "ts",
        );
        expect(minMs).toBe(t0);
        expect(maxMs).toBe(t1);
        expect(values[0]).toBeCloseTo((t1 - t0) / 1000, 3);
        expect(values[1]).toBe(0);
        expect(values[2]).toBe(0);
        expect(values[3]).toBe(0);
        expect(values[4]).toBe(0);
        expect(values[5]).toBe(0);
    });

    it("treats the numeric value 0 as a present timestamp, not missing", () => {
        // Date parses "0" as year 2000 in V8; the point of this test is that
        // a 0 value is NOT skipped as missing: it contributes to min/max.
        const zeroAsDateMs = new Date(String(0)).getTime();
        expect(Number.isNaN(zeroAsDateMs)).toBe(false);

        const withZero = precomputeTemporalValues(
            asFeatures([feat({ ts: 0 })]),
            "ts",
        );
        expect(withZero.minMs).toBe(zeroAsDateMs);
        expect(withZero.maxMs).toBe(zeroAsDateMs);

        // Contrast: a truly-missing value yields the zero-range fallback.
        const withNull = precomputeTemporalValues(
            asFeatures([feat({ ts: null })]),
            "ts",
        );
        expect(withNull.minMs).toBe(0);
        expect(withNull.maxMs).toBe(0);
    });

    it("returns zero range when no feature has a valid timestamp", () => {
        const features = asFeatures([
            feat({ ts: "garbage $$" }),
            feat({ other: "field" }),
            feat(null),
        ]);
        const { values, minMs, maxMs } = precomputeTemporalValues(
            features,
            "ts",
        );
        expect(minMs).toBe(0);
        expect(maxMs).toBe(0);
        expect(Array.from(values)).toEqual([0, 0, 0]);
    });

    it("preserves sub-second precision on narrow ranges via seconds normalization", () => {
        // Two timestamps 250ms apart in the 2020s epoch range.
        const base = Date.parse("2025-03-15T12:00:00.000Z");
        const features = asFeatures([
            feat({ ts: new Date(base).toISOString() }),
            feat({ ts: new Date(base + 250).toISOString() }),
        ]);
        const { values, minMs, maxMs } = precomputeTemporalValues(
            features,
            "ts",
        );
        expect(minMs).toBe(base);
        expect(maxMs).toBe(base + 250);
        // Normalized values differ by exactly 0.25s (Float32-representable).
        expect(values[1] - values[0]).toBeCloseTo(0.25, 4);
    });
});

describe("toFilterRange", () => {
    it("returns null for a null range", () => {
        expect(toFilterRange(null, 1_700_000_000_000)).toBeNull();
    });

    it("converts an ISO range into seconds relative to minMs", () => {
        const minMs = Date.parse("2024-06-01T00:00:00Z");
        const range = toFilterRange(
            ["2024-06-01T00:05:00Z", "2024-06-01T01:00:00Z"],
            minMs,
        );
        expect(range).not.toBeNull();
        expect(range![0]).toBeCloseTo(300, 5);
        expect(range![1]).toBeCloseTo(3600, 5);
    });

    it("produces a range consistent with precomputeTemporalValues normalization", () => {
        const features = asFeatures([
            feat({ ts: "2024-06-01T00:00:00Z" }),
            feat({ ts: "2024-06-01T00:30:00Z" }),
            feat({ ts: "2024-06-01T01:00:00Z" }),
        ]);
        const { values, minMs } = precomputeTemporalValues(features, "ts");
        const range = toFilterRange(
            ["2024-06-01T00:15:00Z", "2024-06-01T00:45:00Z"],
            minMs,
        )!;
        // Only the middle feature falls inside the filter window.
        const inside = Array.from(values).map(
            (v) => v >= range[0] && v <= range[1],
        );
        expect(inside).toEqual([false, true, false]);
    });

    it("can produce negative start values when the range begins before minMs", () => {
        const minMs = Date.parse("2024-06-01T00:00:00Z");
        const range = toFilterRange(
            ["2024-05-31T23:59:00Z", "2024-06-01T00:01:00Z"],
            minMs,
        )!;
        expect(range[0]).toBeCloseTo(-60, 5);
        expect(range[1]).toBeCloseTo(60, 5);
    });
});

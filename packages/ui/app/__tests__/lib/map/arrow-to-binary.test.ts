/**
 * Contract under test — lib/map/arrow-to-binary.ts
 *
 * arrowToBinaryPoints(buffer, temporalField, baseColor) decodes an Arrow IPC
 * buffer into GPU-ready typed arrays, or returns null when the rows are not
 * provably renderable as binary points (#620):
 *
 * - Returns null unless EVERY row has geometry type Point, both
 *   `__longitude`/`__latitude` columns, numeric finite coordinate values,
 *   longitude in [-180, 180], and latitude in [-90, 90].
 * - A missing `__geometry_type` column (old servers) is unknown geometry and
 *   returns null — polygon centroids must never render as scatter points.
 * - Arrow decode/schema failures are caught and return null (never throws).
 * - On success: `length` equals the number of rows; `positions` is an
 *   interleaved Float32Array [lon0, lat0, lon1, lat1, ...]; `colors` is a
 *   Uint8Array with `baseColor` RGBA replicated per feature.
 * - When `temporalField` names an existing column, `filterValues` holds
 *   seconds-since-min for each row, and temporalMinMs/temporalMaxMs hold the
 *   min/max epoch in milliseconds. Column values may be epoch numbers
 *   (values < 1e12 are treated as seconds and scaled to ms), date strings
 *   (parsed via Date), or null/unparseable (filterValue 0, excluded from
 *   min/max).
 * - When temporalField is null, missing, or the column has no parseable
 *   values, filterValues are all 0 and temporalMinMs/temporalMaxMs are 0.
 * - `featureIds` come from the `id` column (preferred) or `__id` column,
 *   stringified; when neither exists, synthetic ids `f-<index>` are used.
 */
import { tableFromArrays, tableToIPC, Table } from "apache-arrow";
import { arrowToBinaryPoints } from "@/lib/map/arrow-to-binary";

function toArrayBuffer(table: Table): ArrayBuffer {
    const ipc = tableToIPC(table);
    return ipc.buffer.slice(
        ipc.byteOffset,
        ipc.byteOffset + ipc.byteLength,
    ) as ArrayBuffer;
}

function makeBuffer(columns: Record<string, unknown>): ArrayBuffer {
    // tableFromArrays infers arrow types from JS arrays / typed arrays
    return toArrayBuffer(
        tableFromArrays(columns as Parameters<typeof tableFromArrays>[0]),
    );
}

/** Buffer builder that stamps every row as a Point unless overridden. */
function makePointBuffer(
    columns: Record<string, unknown> & { __longitude: Float64Array },
): ArrayBuffer {
    const n = columns.__longitude.length;
    return makeBuffer({
        __geometry_type: new Array(n).fill("POINT"),
        ...columns,
    });
}

const RED: [number, number, number, number] = [200, 30, 40, 255];

describe("arrowToBinaryPoints", () => {
    it("decodes positions as interleaved [lon, lat] pairs", () => {
        const buffer = makePointBuffer({
            __longitude: Float64Array.from([-122.5, 10.25]),
            __latitude: Float64Array.from([37.75, -45.5]),
        });

        const result = arrowToBinaryPoints(buffer, null, RED);

        expect(result).not.toBeNull();
        expect(result!.length).toBe(2);
        expect(result!.positions).toBeInstanceOf(Float32Array);
        expect(Array.from(result!.positions)).toEqual([
            -122.5, 37.75, 10.25, -45.5,
        ]);
    });

    it("replicates the base color RGBA per feature", () => {
        const buffer = makePointBuffer({
            __longitude: Float64Array.from([0, 1, 2]),
            __latitude: Float64Array.from([0, 1, 2]),
        });

        const result = arrowToBinaryPoints(buffer, null, [10, 20, 30, 128]);

        expect(result).not.toBeNull();
        expect(result!.colors).toBeInstanceOf(Uint8Array);
        expect(result!.colors.length).toBe(12);
        expect(Array.from(result!.colors)).toEqual([
            10, 20, 30, 128, 10, 20, 30, 128, 10, 20, 30, 128,
        ]);
    });

    it("handles an empty table with the full schema", () => {
        const buffer = makeBuffer({
            __geometry_type: [] as string[],
            __longitude: Float64Array.from([]),
            __latitude: Float64Array.from([]),
        });

        const result = arrowToBinaryPoints(buffer, "ts", RED);

        expect(result).not.toBeNull();
        expect(result!.length).toBe(0);
        expect(result!.positions.length).toBe(0);
        expect(result!.colors.length).toBe(0);
        expect(result!.filterValues.length).toBe(0);
        expect(result!.featureIds).toEqual([]);
        expect(result!.temporalMinMs).toBe(0);
        expect(result!.temporalMaxMs).toBe(0);
    });

    it("accepts a large valid Point-only dataset", () => {
        const n = 10_000;
        const lons = new Float64Array(n);
        const lats = new Float64Array(n);
        for (let i = 0; i < n; i++) {
            lons[i] = -180 + (360 * i) / n;
            lats[i] = -90 + (180 * i) / n;
        }
        const buffer = makePointBuffer({
            __longitude: lons,
            __latitude: lats,
        });

        const result = arrowToBinaryPoints(buffer, null, RED);

        expect(result).not.toBeNull();
        expect(result!.length).toBe(n);
        expect(result!.positions.length).toBe(n * 2);
    });

    it("accepts ST_GeometryType-style values case-insensitively", () => {
        const buffer = makeBuffer({
            __geometry_type: ["Point", "ST_Point"],
            __longitude: Float64Array.from([1, 2]),
            __latitude: Float64Array.from([1, 2]),
        });

        const result = arrowToBinaryPoints(buffer, null, RED);

        expect(result).not.toBeNull();
        expect(result!.length).toBe(2);
    });

    describe("non-point and invalid rows return null (#620)", () => {
        it("rejects polygon rows even with valid centroid coordinates", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POLYGON", "POLYGON"],
                __longitude: Float64Array.from([-122.4, 10.0]),
                __latitude: Float64Array.from([37.8, 20.0]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects mixed geometry (a single non-point row poisons the batch)", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT", "LINESTRING", "POINT"],
                __longitude: Float64Array.from([0, 1, 2]),
                __latitude: Float64Array.from([0, 1, 2]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects MultiPoint rows", () => {
            const buffer = makeBuffer({
                __geometry_type: ["MULTIPOINT"],
                __longitude: Float64Array.from([5]),
                __latitude: Float64Array.from([5]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects null geometry type values", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT", null],
                __longitude: Float64Array.from([0, 1]),
                __latitude: Float64Array.from([0, 1]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects old-server buffers without a __geometry_type column", () => {
            const buffer = makeBuffer({
                __longitude: Float64Array.from([-122.5, 10.25]),
                __latitude: Float64Array.from([37.75, -45.5]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects buffers missing the longitude column", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT"],
                __latitude: Float64Array.from([37.75]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects buffers missing the latitude column", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT"],
                __longitude: Float64Array.from([-122.5]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects buffers missing both coordinate columns", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT", "POINT", "POINT"],
                value: Float64Array.from([1, 2, 3]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects NaN coordinates", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT", "POINT"],
                __longitude: Float64Array.from([0, NaN]),
                __latitude: Float64Array.from([0, 10]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects infinite coordinates", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT"],
                __longitude: Float64Array.from([Infinity]),
                __latitude: Float64Array.from([0]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects null coordinate values", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT", "POINT"],
                __longitude: [0, null] as unknown as number[],
                __latitude: [0, 10] as unknown as number[],
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects longitude outside [-180, 180]", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT"],
                __longitude: Float64Array.from([180.001]),
                __latitude: Float64Array.from([0]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("rejects latitude outside [-90, 90]", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT"],
                __longitude: Float64Array.from([0]),
                __latitude: Float64Array.from([-90.5]),
            });

            expect(arrowToBinaryPoints(buffer, null, RED)).toBeNull();
        });

        it("accepts boundary coordinates exactly at the valid range edges", () => {
            const buffer = makeBuffer({
                __geometry_type: ["POINT", "POINT"],
                __longitude: Float64Array.from([-180, 180]),
                __latitude: Float64Array.from([90, -90]),
            });

            const result = arrowToBinaryPoints(buffer, null, RED);

            expect(result).not.toBeNull();
            expect(result!.length).toBe(2);
        });

        it("returns null instead of throwing on an undecodable buffer", () => {
            const garbage = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]).buffer;

            expect(arrowToBinaryPoints(garbage, null, RED)).toBeNull();
        });

        it("returns null instead of throwing on an empty buffer", () => {
            expect(arrowToBinaryPoints(new ArrayBuffer(0), null, RED)).toBeNull();
        });
    });

    describe("temporal filter values", () => {
        it("normalizes epoch-millisecond numbers to seconds-since-min", () => {
            const base = 1.7e12; // >= 1e12 → already milliseconds
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0, 0]),
                __latitude: Float64Array.from([0, 0, 0]),
                ts: Float64Array.from([base + 5000, base, base + 12_000]),
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            expect(result!.temporalMinMs).toBe(base);
            expect(result!.temporalMaxMs).toBe(base + 12_000);
            expect(Array.from(result!.filterValues)).toEqual([5, 0, 12]);
        });

        it("treats small epoch numbers (< 1e12) as seconds and scales to ms", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0]),
                __latitude: Float64Array.from([0, 0]),
                ts: Float64Array.from([100, 160]), // epoch seconds
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            expect(result!.temporalMinMs).toBe(100_000);
            expect(result!.temporalMaxMs).toBe(160_000);
            expect(Array.from(result!.filterValues)).toEqual([0, 60]);
        });

        it("handles bigint epoch-millisecond columns (Int64)", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0]),
                __latitude: Float64Array.from([0, 0]),
                ts: BigInt64Array.from([1_700_000_000_000n, 1_700_000_060_000n]),
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            expect(result!.temporalMinMs).toBe(1_700_000_000_000);
            expect(result!.temporalMaxMs).toBe(1_700_000_060_000);
            expect(Array.from(result!.filterValues)).toEqual([0, 60]);
        });

        it("parses string date columns via Date", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0]),
                __latitude: Float64Array.from([0, 0]),
                ts: ["2024-01-01T00:00:30Z", "2024-01-01T00:00:00Z"],
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            const t0 = Date.parse("2024-01-01T00:00:00Z");
            expect(result!.temporalMinMs).toBe(t0);
            expect(result!.temporalMaxMs).toBe(t0 + 30_000);
            expect(Array.from(result!.filterValues)).toEqual([30, 0]);
        });

        it("gives unparseable/null values filterValue 0 and excludes them from min/max", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0, 0]),
                __latitude: Float64Array.from([0, 0, 0]),
                ts: ["2024-06-01T00:00:10Z", "not-a-date", "2024-06-01T00:00:00Z"],
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            const t0 = Date.parse("2024-06-01T00:00:00Z");
            expect(result!.temporalMinMs).toBe(t0);
            expect(result!.temporalMaxMs).toBe(t0 + 10_000);
            expect(Array.from(result!.filterValues)).toEqual([10, 0, 0]);
        });

        it("gives null values filterValue 0 and excludes them from min/max", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0, 0]),
                __latitude: Float64Array.from([0, 0, 0]),
                ts: ["2024-06-01T00:00:20Z", null, "2024-06-01T00:00:00Z"],
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            const t0 = Date.parse("2024-06-01T00:00:00Z");
            expect(result!.temporalMinMs).toBe(t0);
            expect(result!.temporalMaxMs).toBe(t0 + 20_000);
            expect(Array.from(result!.filterValues)).toEqual([20, 0, 0]);
        });

        it("returns zeroed temporal data when no value is parseable", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0]),
                __latitude: Float64Array.from([0, 0]),
                ts: ["nope", "also nope"],
            });

            const result = arrowToBinaryPoints(buffer, "ts", RED);

            expect(result!.temporalMinMs).toBe(0);
            expect(result!.temporalMaxMs).toBe(0);
            expect(Array.from(result!.filterValues)).toEqual([0, 0]);
        });

        it("returns zeroed temporal data when temporalField is null", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0]),
                __latitude: Float64Array.from([0]),
                ts: Float64Array.from([1.7e12]),
            });

            const result = arrowToBinaryPoints(buffer, null, RED);

            expect(result!.temporalMinMs).toBe(0);
            expect(result!.temporalMaxMs).toBe(0);
            expect(Array.from(result!.filterValues)).toEqual([0]);
        });

        it("returns zeroed temporal data when the named column does not exist", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0]),
                __latitude: Float64Array.from([0]),
            });

            const result = arrowToBinaryPoints(buffer, "missing_col", RED);

            expect(result!.temporalMinMs).toBe(0);
            expect(result!.temporalMaxMs).toBe(0);
            expect(Array.from(result!.filterValues)).toEqual([0]);
        });
    });

    describe("feature ids", () => {
        it("uses the 'id' column, stringified", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0]),
                __latitude: Float64Array.from([0, 0]),
                id: ["feat-a", "feat-b"],
            });

            const result = arrowToBinaryPoints(buffer, null, RED);

            expect(result!.featureIds).toEqual(["feat-a", "feat-b"]);
        });

        it("falls back to the '__id' column when 'id' is absent", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0]),
                __latitude: Float64Array.from([0, 0]),
                __id: Float64Array.from([7, 8]),
            });

            const result = arrowToBinaryPoints(buffer, null, RED);

            expect(result!.featureIds).toEqual(["7", "8"]);
        });

        it("synthesizes f-<index> ids when no id column exists", () => {
            const buffer = makePointBuffer({
                __longitude: Float64Array.from([0, 0, 0]),
                __latitude: Float64Array.from([0, 0, 0]),
            });

            const result = arrowToBinaryPoints(buffer, null, RED);

            expect(result!.featureIds).toEqual(["f-0", "f-1", "f-2"]);
        });
    });
});

describe("arrowToBinaryPoints with a color field (#1194)", () => {
    const points = (values: unknown[]) =>
        makePointBuffer({
            __longitude: Float64Array.from(values.map((_, i) => i)),
            __latitude: Float64Array.from(values.map(() => 0)),
            cluster_id: values,
        });

    const rgbaAt = (colors: Uint8Array, i: number) => Array.from(colors.slice(i * 4, i * 4 + 4));

    it("colors each point by its value and carries the legend", () => {
        const result = arrowToBinaryPoints(points(["a", "b", "a"]), null, RED, "cluster_id");

        expect(result).not.toBeNull();
        const scale = result!.colorScale!;
        expect(scale.field).toBe("cluster_id");
        expect(scale.legend.map((e) => [e.label, e.count])).toEqual([["a", 2], ["b", 1]]);
        expect(rgbaAt(result!.colors, 0)).toEqual(scale.colorOf("a"));
        expect(rgbaAt(result!.colors, 1)).toEqual(scale.colorOf("b"));
        expect(rgbaAt(result!.colors, 2)).toEqual(scale.colorOf("a"));
        expect(scale.colorOf("a")).not.toEqual(scale.colorOf("b"));
    });

    it("reads a column the table lacks as missing rather than failing", () => {
        const result = arrowToBinaryPoints(points(["a"]), null, RED, "no_such_column");

        expect(result!.colorScale!.legend).toEqual([
            expect.objectContaining({ kind: "missing", count: 1 }),
        ]);
    });

    it("keeps the base color and no legend without a color field", () => {
        const result = arrowToBinaryPoints(points(["a"]), null, RED);

        expect(result!.colorScale).toBeUndefined();
        expect(rgbaAt(result!.colors, 0)).toEqual(RED);
    });
});

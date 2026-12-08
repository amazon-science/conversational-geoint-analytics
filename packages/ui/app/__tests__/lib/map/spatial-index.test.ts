/**
 * Contract under test — lib/map/spatial-index.ts
 *
 * - buildSpatialIndex(positions, length): builds a KDBush index over the
 *   interleaved [lon, lat] positions array and returns { index, length }.
 *   The index must be finished (queryable) and contain exactly `length`
 *   points at the correct coordinates.
 * - queryViewport(spatialIndex, bounds): returns the indices of all points
 *   whose coordinates fall within [west..east] x [south..north] (inclusive
 *   bounds), and no others.
 * - sliceBinaryData(fullData, visibleIndices): produces a new BinaryPointData
 *   containing only the selected features, preserving per-feature ordering
 *   given by visibleIndices — positions (2/feature), colors (4/feature),
 *   filterValues, featureIds — with length = visibleIndices.length and
 *   temporalMinMs/temporalMaxMs carried over unchanged.
 *
 * NOTE on the kdbush mock: the real `kdbush` package ships ESM-only and the
 * repo jest config does not transform node_modules, so we substitute a
 * semantics-preserving fake that implements the same public contract
 * (constructor(numItems), add(x, y) → index, finish(), range(minX, minY,
 * maxX, maxY) → indices with inclusive bounds). All logic in the module
 * under test remains real.
 */
jest.mock("kdbush", () => ({
    __esModule: true,
    default: class KDBushFake {
        numItems: number;
        coords: [number, number][] = [];
        finished = false;

        constructor(numItems: number) {
            this.numItems = numItems;
        }

        add(x: number, y: number): number {
            this.coords.push([x, y]);
            return this.coords.length - 1;
        }

        finish(): this {
            this.finished = true;
            return this;
        }

        range(
            minX: number,
            minY: number,
            maxX: number,
            maxY: number,
        ): number[] {
            if (!this.finished) {
                throw new Error("Index not finished — call finish() first");
            }
            if (this.coords.length !== this.numItems) {
                throw new Error(
                    `Expected ${this.numItems} points, got ${this.coords.length}`,
                );
            }
            const out: number[] = [];
            this.coords.forEach(([x, y], i) => {
                if (x >= minX && x <= maxX && y >= minY && y <= maxY) {
                    out.push(i);
                }
            });
            return out;
        }
    },
}));

import {
    buildSpatialIndex,
    queryViewport,
    sliceBinaryData,
} from "@/lib/map/spatial-index";
import type { BinaryPointData } from "@/lib/map/arrow-to-binary";
import { buildCategoryColorScale } from "@/lib/map/category-colors";

// [lon, lat] per point: p0 (0,0), p1 (10,10), p2 (-5,5), p3 (10.5,9.5)
const POSITIONS = Float32Array.from([0, 0, 10, 10, -5, 5, 10.5, 9.5]);

describe("buildSpatialIndex", () => {
    it("indexes every point and reports the length", () => {
        const si = buildSpatialIndex(POSITIONS, 4);

        expect(si.length).toBe(4);
        // A query covering the full extent returns every point exactly once
        const all = queryViewport(si, {
            west: -180,
            south: -90,
            east: 180,
            north: 90,
        });
        expect([...all].sort((a, b) => a - b)).toEqual([0, 1, 2, 3]);
    });

    it("indexes points at their [lon, lat] coordinates (not swapped)", () => {
        const si = buildSpatialIndex(POSITIONS, 4);

        // p2 is at lon=-5, lat=5. A box around (-5, 5) must contain it...
        const around = queryViewport(si, {
            west: -6,
            south: 4,
            east: -4,
            north: 6,
        });
        expect(around).toEqual([2]);

        // ...and a box around the swapped coords (5, -5) must not.
        const swapped = queryViewport(si, {
            west: 4,
            south: -6,
            east: 6,
            north: -4,
        });
        expect(swapped).toEqual([]);
    });

    it("handles zero points", () => {
        const si = buildSpatialIndex(new Float32Array(0), 0);
        expect(si.length).toBe(0);
        expect(
            queryViewport(si, { west: -180, south: -90, east: 180, north: 90 }),
        ).toEqual([]);
    });
});

describe("queryViewport", () => {
    const si = buildSpatialIndex(POSITIONS, 4);

    it("returns only points inside the bounds", () => {
        const hits = queryViewport(si, {
            west: 9,
            south: 9,
            east: 11,
            north: 11,
        });
        expect([...hits].sort((a, b) => a - b)).toEqual([1, 3]);
    });

    it("excludes points outside the bounds", () => {
        const hits = queryViewport(si, {
            west: -1,
            south: -1,
            east: 1,
            north: 1,
        });
        expect(hits).toEqual([0]);
    });

    it("returns an empty array when nothing intersects", () => {
        const hits = queryViewport(si, {
            west: 100,
            south: 100,
            east: 110,
            north: 110,
        });
        expect(hits).toEqual([]);
    });
});

describe("sliceBinaryData", () => {
    const fullData: BinaryPointData = {
        positions: Float32Array.from([0, 1, 10, 11, 20, 21, 30, 31]),
        colors: Uint8Array.from([
            1, 2, 3, 4, // feature 0
            11, 12, 13, 14, // feature 1
            21, 22, 23, 24, // feature 2
            31, 32, 33, 34, // feature 3
        ]),
        filterValues: Float32Array.from([0, 5, 10, 15]),
        featureIds: ["a", "b", "c", "d"],
        length: 4,
        temporalMinMs: 1_000,
        temporalMaxMs: 16_000,
    };

    it("extracts the selected features in the given order", () => {
        const sliced = sliceBinaryData(fullData, [3, 1]);

        expect(sliced.length).toBe(2);
        expect(Array.from(sliced.positions)).toEqual([30, 31, 10, 11]);
        expect(Array.from(sliced.colors)).toEqual([
            31, 32, 33, 34, 11, 12, 13, 14,
        ]);
        expect(Array.from(sliced.filterValues)).toEqual([15, 5]);
        expect(sliced.featureIds).toEqual(["d", "b"]);
    });

    it("carries over the temporal range unchanged", () => {
        const sliced = sliceBinaryData(fullData, [2]);
        expect(sliced.temporalMinMs).toBe(1_000);
        expect(sliced.temporalMaxMs).toBe(16_000);
    });

    it("produces fresh typed arrays (does not alias the source)", () => {
        const sliced = sliceBinaryData(fullData, [0, 1, 2, 3]);
        sliced.positions[0] = 999;
        sliced.colors[0] = 99;
        expect(fullData.positions[0]).toBe(0);
        expect(fullData.colors[0]).toBe(1);
    });

    it("returns empty arrays for an empty index list", () => {
        const sliced = sliceBinaryData(fullData, []);
        expect(sliced.length).toBe(0);
        expect(sliced.positions.length).toBe(0);
        expect(sliced.colors.length).toBe(0);
        expect(sliced.filterValues.length).toBe(0);
        expect(sliced.featureIds).toEqual([]);
    });
});

describe("integration: build → query → slice", () => {
    it("slices exactly the features visible in a viewport", () => {
        const fullData: BinaryPointData = {
            positions: POSITIONS,
            colors: Uint8Array.from([
                1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4,
            ]),
            filterValues: Float32Array.from([0, 1, 2, 3]),
            featureIds: ["p0", "p1", "p2", "p3"],
            length: 4,
            temporalMinMs: 0,
            temporalMaxMs: 3_000,
        };
        const si = buildSpatialIndex(fullData.positions, fullData.length);
        const visible = queryViewport(si, {
            west: 9,
            south: 9,
            east: 11,
            north: 11,
        });
        const sliced = sliceBinaryData(
            fullData,
            [...visible].sort((a, b) => a - b),
        );

        expect(sliced.featureIds).toEqual(["p1", "p3"]);
        expect(Array.from(sliced.positions)).toEqual([10, 10, 10.5, 9.5]);
    });
});

describe("sliceBinaryData with a color scale (#1194)", () => {
    it("keeps the whole layer's legend on the visible slice", () => {
        const colorScale = buildCategoryColorScale("cluster_id", ["a", "b"]);
        const full: BinaryPointData = {
            positions: Float32Array.from([0, 0, 1, 1]),
            colors: new Uint8Array(8),
            filterValues: new Float32Array(2),
            featureIds: ["p0", "p1"],
            length: 2,
            temporalMinMs: 0,
            temporalMaxMs: 0,
            colorScale,
        };

        expect(sliceBinaryData(full, [1]).colorScale).toBe(colorScale);
    });
});

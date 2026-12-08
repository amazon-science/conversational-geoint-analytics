/**
 * Contract under test — lib/map/lod-layer-factory.ts
 *
 * - getLODMode(zoom, featureCount): returns "detail" when featureCount is
 *   below the 5,000-feature minimum regardless of zoom; otherwise returns
 *   "aggregate" for zoom < 8 and "detail" for zoom >= 8.
 *
 * - createLODLayer(datasetId, binaryData, mode, color, filterRange,
 *   temporalField):
 *   - mode "aggregate" → a non-pickable HeatmapLayer with id
 *     `dataset-<id>-heatmap-lod`, whose data is the de-interleaved
 *     [lon, lat] pairs from binaryData.positions, and whose color ramp is
 *     built from the supplied color (topping out at white).
 *   - mode "detail" → a pickable ScatterplotLayer with id
 *     `dataset-<id>-binary`, binary attributes ({ value, size }) for
 *     position (size 2) and fill color (size 4), and data
 *     { length: binaryData.length }.
 *   - The DataFilterExtension and its getFilterValue attribute are always
 *     attached (deck.gl ignores an extension added to an existing layer id).
 *     Filtering is switched on (filterEnabled) ONLY when temporalField is
 *     set AND filterRange is non-null AND binaryData.temporalMinMs > 0;
 *     otherwise filterEnabled is false.
 */
// @mapbox/tiny-sdf ships ESM-only and is pulled in by @deck.gl/layers for
// TextLayer (which this module never uses). Stub it so the CJS jest runtime
// can load the deck.gl barrel; ScatterplotLayer/HeatmapLayer stay real.
jest.mock("@mapbox/tiny-sdf", () => ({
    __esModule: true,
    default: class TinySDFStub {},
}));

import { ScatterplotLayer } from "@deck.gl/layers";
import { HeatmapLayer } from "@deck.gl/aggregation-layers";
import { getLODMode, createLODLayer } from "@/lib/map/lod-layer-factory";
import type { BinaryPointData } from "@/lib/map/arrow-to-binary";

function makeBinaryData(
    overrides: Partial<BinaryPointData> = {},
): BinaryPointData {
    return {
        positions: Float32Array.from([-122, 37, 10, 20]),
        colors: Uint8Array.from([255, 0, 0, 255, 0, 255, 0, 255]),
        filterValues: Float32Array.from([0, 60]),
        featureIds: ["a", "b"],
        length: 2,
        temporalMinMs: 0,
        temporalMaxMs: 0,
        ...overrides,
    };
}

const COLOR: [number, number, number, number] = [50, 100, 150, 255];

describe("getLODMode", () => {
    it("returns detail when feature count is below the aggregation minimum", () => {
        expect(getLODMode(0, 4_999)).toBe("detail");
        expect(getLODMode(15, 0)).toBe("detail");
    });

    it("returns aggregate for large datasets at low zoom", () => {
        expect(getLODMode(0, 5_000)).toBe("aggregate");
        expect(getLODMode(7.9, 1_000_000)).toBe("aggregate");
    });

    it("returns detail for large datasets at or above the zoom threshold", () => {
        expect(getLODMode(8, 5_000)).toBe("detail");
        expect(getLODMode(12, 1_000_000)).toBe("detail");
    });
});

describe("createLODLayer — aggregate mode", () => {
    const layer = createLODLayer(
        "ds1",
        makeBinaryData(),
        "aggregate",
        COLOR,
        null,
        null,
    );

    it("creates a HeatmapLayer with the dataset-scoped id", () => {
        expect(layer).toBeInstanceOf(HeatmapLayer);
        expect(layer.id).toBe("dataset-ds1-heatmap-lod");
    });

    it("de-interleaves positions into [lon, lat] pairs as the layer data", () => {
        expect(layer.props.data).toEqual([
            [-122, 37],
            [10, 20],
        ]);
    });

    it("is not pickable", () => {
        expect(layer.props.pickable).toBe(false);
    });

    it("builds the color ramp from the supplied color, ending in white", () => {
        const props = layer.props as unknown as {
            colorRange: number[][];
        };
        expect(props.colorRange).toHaveLength(6);
        for (const stop of props.colorRange.slice(0, 5)) {
            expect(stop.slice(0, 3)).toEqual([50, 100, 150]);
        }
        expect(props.colorRange[5].slice(0, 3)).toEqual([255, 255, 255]);
        // Alpha increases across the ramp
        const alphas = props.colorRange.map((s) => s[3]);
        expect([...alphas].sort((a, b) => a - b)).toEqual(alphas);
    });
});

describe("createLODLayer — detail mode", () => {
    it("creates a pickable ScatterplotLayer with binary attributes", () => {
        const data = makeBinaryData();
        const layer = createLODLayer("ds2", data, "detail", COLOR, null, null);

        expect(layer).toBeInstanceOf(ScatterplotLayer);
        expect(layer.id).toBe("dataset-ds2-binary");
        expect(layer.props.pickable).toBe(true);
        expect(layer.props.data).toEqual({ length: 2 });

        const props = layer.props as unknown as {
            getPosition: { value: Float32Array; size: number };
            getFillColor: { value: Uint8Array; size: number };
        };
        expect(props.getPosition.value).toBe(data.positions);
        expect(props.getPosition.size).toBe(2);
        expect(props.getFillColor.value).toBe(data.colors);
        expect(props.getFillColor.size).toBe(4);
    });

    it("attaches the temporal filter when field, range, and temporal data exist", () => {
        const data = makeBinaryData({
            temporalMinMs: 1_700_000_000_000,
            temporalMaxMs: 1_700_000_060_000,
        });
        const layer = createLODLayer(
            "ds3",
            data,
            "detail",
            COLOR,
            [0, 60],
            "timestamp",
        );

        const props = layer.props as unknown as {
            filterRange: [number, number];
            filterEnabled: boolean;
            getFilterValue: { value: Float32Array; size: number };
            extensions: unknown[];
        };
        expect(props.filterRange).toEqual([0, 60]);
        expect(props.filterEnabled).toBe(true);
        expect(props.getFilterValue.value).toBe(data.filterValues);
        expect(props.getFilterValue.size).toBe(1);
        expect(props.extensions).toHaveLength(1);
    });

    it.each([
        [
            "temporalField is null",
            { temporalMinMs: 1_700_000_000_000 },
            [0, 60] as [number, number],
            null,
        ],
        [
            "filterRange is null",
            { temporalMinMs: 1_700_000_000_000 },
            null,
            "timestamp",
        ],
        [
            "temporalMinMs is 0 (no temporal data)",
            {},
            [0, 60] as [number, number],
            "timestamp",
        ],
    ])(
        "keeps the extension but disables the filter when %s",
        (_desc, overrides, filterRange, temporalField) => {
            const layer = createLODLayer(
                "ds4",
                makeBinaryData(overrides),
                "detail",
                COLOR,
                filterRange,
                temporalField,
            );

            const props = layer.props as unknown as {
                filterEnabled: boolean;
                extensions: unknown[];
            };
            expect(props.filterEnabled).toBe(false);
            expect(props.extensions).toHaveLength(1);
        },
    );
});

describe("createLODLayer appearance", () => {
    const color: [number, number, number, number] = [10, 20, 30, 180];

    it("defaults to full opacity and the clamped meters radius", () => {
        const layer = createLODLayer("ds", makeBinaryData(), "detail", color, null, null);
        expect(layer.props.opacity).toBe(1);
        expect((layer.props as Record<string, unknown>).radiusMinPixels).toBe(3);
        expect((layer.props as Record<string, unknown>).radiusMaxPixels).toBe(20);
    });

    it("applies opacity and a pixel radius for a set width", () => {
        const layer = createLODLayer("ds", makeBinaryData(), "detail", color, null, null, {
            opacity: 0.3,
            width: 7,
        });
        const props = layer.props as Record<string, unknown>;
        expect(props.opacity).toBe(0.3);
        expect(props.radiusUnits).toBe("pixels");
        expect(props.getRadius).toBe(7);
    });

    it("applies opacity to the aggregate heatmap too", () => {
        const layer = createLODLayer("ds", makeBinaryData(), "aggregate", color, null, null, {
            opacity: 0.5,
        });
        expect(layer).toBeInstanceOf(HeatmapLayer);
        expect(layer.props.opacity).toBe(0.5);
    });
});

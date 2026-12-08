import { ScatterplotLayer } from "@deck.gl/layers";
import { HeatmapLayer } from "@deck.gl/aggregation-layers";
import { DataFilterExtension } from "@deck.gl/extensions";
import type { BinaryPointData } from "./arrow-to-binary";

// Zoom threshold for LOD switching. Below this → aggregated, above → individual.
const LOD_ZOOM_THRESHOLD = 8;
// Minimum features before aggregation kicks in
const LOD_MIN_FEATURES = 5_000;

const dataFilterExtension = new DataFilterExtension({ filterSize: 1 });

export type LODMode = "aggregate" | "detail";

export function getLODMode(
    zoom: number,
    featureCount: number,
): LODMode {
    if (featureCount < LOD_MIN_FEATURES) return "detail";
    return zoom < LOD_ZOOM_THRESHOLD ? "aggregate" : "detail";
}

/**
 * - aggregate: HeatmapLayer (GPU-based density) — no per-feature picking
 * - detail: ScatterplotLayer with binary attributes — per-feature picking
 */
/** Per-layer appearance the LOD layer honours; absent = defaults. */
export interface LODLayerAppearance {
    /** 0..1 layer opacity. */
    opacity?: number;
    /** Point radius in pixels (detail mode only). */
    width?: number;
}

export function createLODLayer(
    datasetId: string,
    binaryData: BinaryPointData,
    mode: LODMode,
    color: [number, number, number, number],
    filterRange: [number, number] | null,
    temporalField: string | null,
    appearance: LODLayerAppearance = {},
): ScatterplotLayer | HeatmapLayer {
    const opacity = appearance.opacity ?? 1;
    if (mode === "aggregate") {
        // Extract position array for HeatmapLayer (needs [lon, lat] pairs)
        const positions: [number, number][] = new Array(binaryData.length);
        for (let i = 0; i < binaryData.length; i++) {
            positions[i] = [
                binaryData.positions[i * 2],
                binaryData.positions[i * 2 + 1],
            ];
        }

        return new HeatmapLayer({
            id: `dataset-${datasetId}-heatmap-lod`,
            data: positions,
            getPosition: (d: [number, number]) => d,
            getWeight: 1,
            radiusPixels: 30,
            intensity: 1,
            threshold: 0.05,
            colorRange: [
                [color[0], color[1], color[2], 40],
                [color[0], color[1], color[2], 80],
                [color[0], color[1], color[2], 120],
                [color[0], color[1], color[2], 180],
                [color[0], color[1], color[2], 220],
                [255, 255, 255, 240],
            ],
            pickable: false,
            opacity,
        } as Record<string, unknown>);
    }

    const hasFilter = !!temporalField && !!filterRange && binaryData.temporalMinMs > 0;
    return new ScatterplotLayer({
        id: `dataset-${datasetId}-binary`,
        data: { length: binaryData.length },
        getPosition: { value: binaryData.positions, size: 2 },
        getFillColor: { value: binaryData.colors, size: 4 },
        // Always attach the extension and toggle filterEnabled: deck.gl builds
        // a layer's shaders once, so adding the extension to an existing
        // layer id later is silently ignored.
        extensions: [dataFilterExtension],
        getFilterValue: { value: binaryData.filterValues, size: 1 },
        filterRange: filterRange ?? [0, 0],
        filterEnabled: hasFilter,
        pickable: true,
        opacity,
        // A set width is the point radius in pixels; otherwise the default
        // meters radius clamped to 3-20 px.
        ...(appearance.width !== undefined
            ? { radiusUnits: "pixels", getRadius: appearance.width, radiusMinPixels: 0, radiusMaxPixels: 100 }
            : { radiusMinPixels: 3, radiusMaxPixels: 20 }),
        parameters: { depthTest: false },
    } as Record<string, unknown>);
}

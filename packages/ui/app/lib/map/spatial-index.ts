import KDBush from "kdbush";
import type { BinaryPointData } from "./arrow-to-binary";

export interface SpatialIndex {
    index: KDBush;
    length: number;
}

/**
 * Build a KDBush spatial index from a BinaryPointData positions array.
 * Runs once per data load. KDBush.range() returns results in <5ms for 1M points.
 */
export function buildSpatialIndex(
    positions: Float32Array,
    length: number,
): SpatialIndex {
    const index = new KDBush(length);
    for (let i = 0; i < length; i++) {
        index.add(positions[i * 2], positions[i * 2 + 1]);
    }
    index.finish();
    return { index, length };
}

export interface ViewportBounds {
    west: number;
    south: number;
    east: number;
    north: number;
}

/**
 * Query the spatial index for feature indices within the given viewport bounds.
 */
export function queryViewport(
    spatialIndex: SpatialIndex,
    bounds: ViewportBounds,
): number[] {
    return spatialIndex.index.range(
        bounds.west,
        bounds.south,
        bounds.east,
        bounds.north,
    );
}

/**
 * Slice binary data arrays to only include features at the given indices.
 * Produces a new BinaryPointData with contiguous typed arrays for GPU upload.
 */
export function sliceBinaryData(
    fullData: BinaryPointData,
    visibleIndices: number[],
): BinaryPointData {
    const n = visibleIndices.length;
    const positions = new Float32Array(n * 2);
    const colors = new Uint8Array(n * 4);
    const filterValues = new Float32Array(n);
    const featureIds: string[] = new Array(n);

    for (let i = 0; i < n; i++) {
        const src = visibleIndices[i];
        positions[i * 2] = fullData.positions[src * 2];
        positions[i * 2 + 1] = fullData.positions[src * 2 + 1];
        colors[i * 4] = fullData.colors[src * 4];
        colors[i * 4 + 1] = fullData.colors[src * 4 + 1];
        colors[i * 4 + 2] = fullData.colors[src * 4 + 2];
        colors[i * 4 + 3] = fullData.colors[src * 4 + 3];
        filterValues[i] = fullData.filterValues[src];
        featureIds[i] = fullData.featureIds[src];
    }

    return {
        positions,
        colors,
        filterValues,
        featureIds,
        length: n,
        temporalMinMs: fullData.temporalMinMs,
        temporalMaxMs: fullData.temporalMaxMs,
        // The legend describes the whole layer, not the visible slice.
        ...(fullData.colorScale ? { colorScale: fullData.colorScale } : {}),
    };
}

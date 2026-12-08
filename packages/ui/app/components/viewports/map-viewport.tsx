"use client";

import { useState, useCallback, useMemo, useRef } from "react";
import { luma } from "@luma.gl/core";
import { webgl2Adapter } from "@luma.gl/webgl";
import { DeckGL } from "@deck.gl/react";
import { GeoJsonLayer, TextLayer } from "@deck.gl/layers";
import type { ScatterplotLayer } from "@deck.gl/layers";
import { HeatmapLayer } from "@deck.gl/aggregation-layers";
import { DataFilterExtension } from "@deck.gl/extensions";
import { WebMercatorViewport, FlyToInterpolator } from "@deck.gl/core";
import { Map } from "react-map-gl/maplibre";
import { useTheme } from "next-themes";
import * as maplibregl from "maplibre-gl";
import type { MapViewState, PickingInfo } from "@deck.gl/core";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import type { MapLayerV1 } from "@/lib/types/viewport-types";
import { useSelectionStore } from "@/lib/store";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { isLayerVisible, readMapStateFromRecord } from "@/lib/store/map-state";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";
import { useObjectData, useMapDataArrow } from "@/hooks/use-workspace-objects";
import type { GeoJSONFeatureCollection } from "@fangorn/core";
import { arrowToBinaryPoints, type BinaryPointData } from "@/lib/map/arrow-to-binary";
import { buildCategoryColorScale, rgbaToHex, type CategoryColorScale } from "@/lib/map/category-colors";
import { parseLayerStyle } from "@/lib/map/layer-style";
import { buildLayerLabels } from "@/lib/map/layer-labels";
import { MapLayersPanel } from "@/components/viewports/map-layers-panel";
import { MapLegend, type MapLegendLayer } from "@/components/viewports/map-legend";
import { getLODMode, createLODLayer, type LODMode } from "@/lib/map/lod-layer-factory";
import { buildSpatialIndex, queryViewport, sliceBinaryData, type SpatialIndex } from "@/lib/map/spatial-index";
import { precomputeTemporalValues, toFilterRange } from "@/lib/map/temporal-filter";
import { resolveFeatureId, namespacedFeatureKey, isFeatureSelected, isFeatureHovered } from "@/lib/map/feature-identity";
import { debounce, throttle } from "@/lib/utils/async-utils";
import { escapeHtml } from "@/lib/utils/escape-html";
import { useMapNavigation } from "@/hooks/use-map-navigation";
import { usePersistCamera } from "@/hooks/use-persist-camera";
import { useMapSnapshotCapturer } from "@/hooks/use-map-snapshot-capturer";
import { featureCentroid } from "@/lib/map/feature-centroid";
import { buildHeatSources, heatWeight } from "@/lib/map/heat-sources";
import { useReportLayerRuntime, useReportMapView } from "@/hooks/use-report-map-runtime";
import { useRewrittenMapStyle } from "@/hooks/use-rewritten-map-style";
import { useRuntimeConfig } from "@/components/providers/runtime-config-provider";
import { MAPLIBRE_WORKER_URL } from "@/lib/maplibre-worker-config";
import "maplibre-gl/dist/maplibre-gl.css";

luma.registerAdapters([webgl2Adapter]);

// Detect WebGL2 support once at module load (deck.gl v9 requires WebGL2)
const webgl2Supported = (() => {
  if (typeof document === "undefined") return true; // SSR — assume ok
  try {
    const canvas = document.createElement("canvas");
    return !!canvas.getContext("webgl2");
  } catch {
    return false;
  }
})();

// maplibre-gl v6 ships its web worker as a separate module instead of inlining
// it, so under a bundler the worker must be pointed at explicitly — otherwise
// the basemap loads its style but the worker never fetches or parses a vector
// tile and the map draws blank. react-map-gl uses this same namespace instance
// (passed via mapLib below), so configuring it here reaches the map's worker.
// This is MapLibre's documented Next.js/Turbopack setup; see the upstream links
// in scripts/copy-maplibre-worker.mjs.
if (typeof window !== "undefined") {
  maplibregl.setWorkerUrl(MAPLIBRE_WORKER_URL);
}

// Register basemap tile cache service worker on first load
if (typeof window !== "undefined" && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/basemap-sw.js").catch(() => {
    // Silent fail — tiles still work, just uncached
  });
}

const INITIAL_VIEW: MapViewState = {
  longitude: 0,
  latitude: 20,
  zoom: 2,
  pitch: 0,
  bearing: 0,
};

// Basemap styles — configurable per deployment (e.g. airgapped) via runtime
// config read server-side; see lib/runtime-config.ts. Defaults: local positron
// style (public/map-styles/) + CARTO dark mode.
const DEFAULT_MAP_STYLE = "/map-styles/positron-fangorn.json";
const DEFAULT_MAP_STYLE_DARK = "/map-styles/dark-matter-fangorn.json";

/** Automatic layer colors by position; exported for the Layers panel swatches. */
export const LAYER_COLORS: [number, number, number, number][] = [
  [95, 138, 111, 180],
  [78, 111, 139, 180],
  [212, 149, 74, 180],
  [194, 70, 57, 180],
  [107, 139, 111, 180],
  [155, 149, 140, 180],
];

const ANNOTATION_COLORS = {
  marker: "#ef4444",
  rectangle: "#3b82f6",
  line: "#f59e0b",
  default: "#5f8a6f",
} as const;

// Single shared instance — DataFilterExtension is stateless
const dataFilterExtension = new DataFilterExtension({ filterSize: 1 });

// Datasets above this threshold use Arrow IPC binary path for rendering
const BINARY_LAYER_THRESHOLD = 5_000;

/** Heatmap style: kernel radius and the cool-to-hot ramp (blue → red). */
const HEATMAP_RADIUS_PIXELS = 40;
const HEATMAP_COLOR_RANGE: [number, number, number, number][] = [
  [0, 60, 255, 60],
  [0, 180, 220, 120],
  [80, 220, 100, 170],
  [240, 220, 40, 210],
  [235, 120, 30, 235],
  [220, 40, 20, 255],
];

/** Heatmap polygons: one hue from the ramp, per-polygon alpha at most this. */
const HEATMAP_AREA_RGB: [number, number, number] = [235, 90, 30];
const HEATMAP_AREA_ALPHA = 0.3;
/** Adds source color and alpha into the framebuffer, so overlaps accumulate. */
const HEATMAP_ADDITIVE_BLEND = {
  blend: true,
  blendColorSrcFactor: "src-alpha",
  blendColorDstFactor: "one",
  blendAlphaSrcFactor: "one",
  blendAlphaDstFactor: "one",
  blendColorOperation: "add",
  blendAlphaOperation: "add",
  depthCompare: "always",
} as const;

/** Alpha of a layer's own color (matches LAYER_COLORS). */
const LAYER_ALPHA = 180;

/** A deck layer a dataset contributes: its features, plus labels when set. */
type DatasetDeckLayer = GeoJsonLayer | ScatterplotLayer | HeatmapLayer | TextLayer;

function hexToRgba(hex: string, alpha: number): [number, number, number, number] {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return [r, g, b, Math.round(alpha * 255)];
}

/**
 * A layer's appearance as stable primitives. Returned as a fresh object, but
 * the provider only reads its fields, so memoization keys on the values.
 */
function layerAppearance(layer: MapLayerV1): LayerAppearance {
  return {
    color: layer.color,
    opacity: layer.opacity,
    width: layer.width,
    labelField: layer.labelField,
  };
}

interface ViewportBoundsState {
  west: number;
  south: number;
  east: number;
  north: number;
}

/** Per-layer appearance from MapLayerV1; absent fields use the defaults. */
interface LayerAppearance {
  color?: string;
  opacity?: number;
  width?: number;
  labelField?: string;
}

function DatasetLayerProvider({
  viewportId,
  datasetId,
  rawStyle,
  colorIndex,
  appearance,
  zoom,
  viewportBounds,
  onLayerReady,
  onBoundsReady,
  onLegendReady,
}: {
  /** The map this layer is drawn on, for reporting what it loaded. */
  viewportId: string;
  datasetId: string;
  /** Per-map layer style for this dataset (from the map's own state). */
  rawStyle: string;
  colorIndex: number;
  appearance: LayerAppearance;
  zoom: number;
  viewportBounds: ViewportBoundsState | null;
  onLayerReady: (id: string, layers: DatasetDeckLayer[] | null) => void;
  onBoundsReady: (id: string, bounds: [[number, number], [number, number]] | null) => void;
  onLegendReady: (id: string, scale: CategoryColorScale | null) => void;
}) {
  const { data, isPending: dataPending } = useObjectData(datasetId);

  const selectedFeatureIds = useSelectionStore((s) => s.selectedFeatureIds);
  const hoveredFeatureId = useSelectionStore((s) => s.hoveredFeatureId);
  const temporalRange = useSelectionStore((s) => s.temporalRange);
  const { style: layerStyle, weightField, colorField } = parseLayerStyle(rawStyle);
  const isBoundaryLayer = layerStyle === "boundaries";
  const temporalField = useSelectionStore((s) => s.temporalField);
  const mapSpatialExtent = useSelectionStore((s) => s.spatialExtentVisible ? s.spatialExtent : null);
  const { color: colorHex, opacity, width, labelField } = appearance;
  // Memoized: the color is a dependency of the Arrow decode below.
  const color = useMemo<[number, number, number, number]>(
    () =>
      colorHex
        ? hexToRgba(colorHex, LAYER_ALPHA / 255)
        : LAYER_COLORS[colorIndex % LAYER_COLORS.length],
    [colorHex, colorIndex],
  );

  const featureCount = useMemo(() => {
    if (!data || !data.is_spatial) return 0;
    const geojson = data.data as GeoJSONFeatureCollection;
    return geojson?.features?.length ?? 0;
  }, [data]);

  // The binary path renders each row as a ScatterplotLayer position, so it is
  // only valid for pure Point data. Use the already-loaded GeoJSON as an early
  // gate: if any observed feature is not a Point (polygon, line, MultiPoint),
  // skip the Arrow request entirely. The GeoJSON endpoint may sample a large
  // dataset, so arrowToBinaryPoints() re-validates every row.
  const allObservedPoints = useMemo(() => {
    if (!data || !data.is_spatial) return false;
    const geojson = data.data as GeoJSONFeatureCollection;
    const features = geojson?.features;
    if (!features?.length) return false;
    return features.every((f) => f.geometry?.type === "Point");
  }, [data]);

  // Labels need each feature's properties, which only the GeoJSON path has.
  const wantBinaryPath =
    featureCount >= BINARY_LAYER_THRESHOLD &&
    layerStyle !== "heatmap" &&
    !labelField &&
    allObservedPoints;

  const {
    data: arrowBuffer,
    isError: arrowError,
    isPending: arrowPending,
  } = useMapDataArrow(datasetId, wantBinaryPath);

  // Decode Arrow IPC → typed arrays (runs once per data load). Returns null
  // when any row is not a valid, in-range Point (or the buffer is malformed).
  const fullBinaryData: BinaryPointData | null = useMemo(() => {
    if (!arrowBuffer || !wantBinaryPath || arrowError) return null;
    return arrowToBinaryPoints(arrowBuffer, temporalField, color, colorField);
  }, [arrowBuffer, wantBinaryPath, arrowError, temporalField, color, colorField]);

  // Use the binary path only when conversion succeeded — a successful Arrow
  // request alone is not sufficient (rows may not be renderable points).
  // Every rejection falls back to the already-loaded GeoJSON rendering.
  const useBinaryPath = fullBinaryData !== null;

  // Build spatial index for viewport culling (runs once per data load)
  const spatialIdx: SpatialIndex | null = useMemo(() => {
    if (!fullBinaryData) return null;
    return buildSpatialIndex(fullBinaryData.positions, fullBinaryData.length);
  }, [fullBinaryData]);

  // Viewport-culled binary data: only features visible in the current viewport.
  // Uses the debounced settledViewState (200ms) to avoid rebuilding on every frame.
  const binaryData: BinaryPointData | null = useMemo(() => {
    if (!fullBinaryData || !spatialIdx) return null;
    if (!viewportBounds) return fullBinaryData;
    const visibleIndices = queryViewport(spatialIdx, viewportBounds);
    // Skip slicing if most features are visible (avoid unnecessary copy)
    if (visibleIndices.length > fullBinaryData.length * 0.9) return fullBinaryData;
    return sliceBinaryData(fullBinaryData, visibleIndices);
  }, [fullBinaryData, spatialIdx, viewportBounds]);

  // LOD mode — aggregate (heatmap) at low zoom, detail (scatter) at high zoom
  // A colored layer always draws individual points: the aggregate density
  // view has one color ramp and would hide the categories at low zoom.
  const lodMode = useMemo<LODMode>(
    () => (colorField ? "detail" : getLODMode(zoom, binaryData?.length ?? 0)),
    [zoom, binaryData?.length, colorField],
  );

  // GeoJSON-path color scale, built from every loaded feature (not the
  // extent-filtered subset) so colors stay put while the filter moves.
  const geojsonColorScale = useMemo<CategoryColorScale | null>(() => {
    if (!colorField || layerStyle === "heatmap" || useBinaryPath) return null;
    if (!data || !data.is_spatial) return null;
    const features = (data.data as GeoJSONFeatureCollection)?.features;
    if (!features?.length) return null;
    return buildCategoryColorScale(
      colorField,
      features.map((f) => (f.properties ?? {})[colorField]),
    );
  }, [colorField, layerStyle, useBinaryPath, data]);
  const colorScale: CategoryColorScale | null = useBinaryPath
    ? fullBinaryData?.colorScale ?? null
    : geojsonColorScale;

  const temporalFilter = useMemo(() => {
    if (useBinaryPath || !data || !data.is_spatial) return null;
    const geojson = data.data as GeoJSONFeatureCollection;
    if (!geojson?.features?.length) return null;
    return precomputeTemporalValues(geojson.features, temporalField);
  }, [data, temporalField, useBinaryPath]);

  // Normalized filter range (works for both paths)
  const temporalMinMs = binaryData?.temporalMinMs ?? temporalFilter?.minMs ?? 0;
  const filterRange = useMemo(
    () => toFilterRange(temporalRange, temporalMinMs),
    [temporalRange, temporalMinMs],
  );

  // GeoJSON path: the features inside the map's spatial extent (null when there is no
  // spatial extent, or on the binary path).
  const extentFiltered = useMemo<GeoJSONFeatureCollection | null>(() => {
    if (useBinaryPath || !mapSpatialExtent || !data || !data.is_spatial) return null;
    const rawGeojson = data.data as GeoJSONFeatureCollection;
    if (!rawGeojson?.features?.length) return null;
    const { west, south, east, north } = mapSpatialExtent;
    const filtered = rawGeojson.features.filter((f) => {
      const geo = f.geometry as { type?: string; coordinates?: unknown } | null;
      if (!geo || !geo.coordinates) return true;
      const centroid = featureCentroid(geo);
      if (!centroid) return true;
      const [lon, lat] = centroid;
      return lon >= west && lon <= east && lat >= south && lat <= north;
    });
    return { ...rawGeojson, features: filtered };
  }, [data, useBinaryPath, mapSpatialExtent]);

  // Heatmap by geometry (see lib/map/heat-sources.ts): points and points
  // sampled along lines feed the HeatmapLayer, polygons become additive fills.
  const heatSources = useMemo(() => {
    if (useBinaryPath || !data || !data.is_spatial) return null;
    if (layerStyle === "heatmap") {
      const features = (extentFiltered ?? (data.data as GeoJSONFeatureCollection))?.features;
      if (!features?.length) return null;
      return buildHeatSources(
        features.map((f) => ({
          geometry: f.geometry as { type?: string; coordinates?: unknown } | null,
          weight: heatWeight(
            f.properties as Record<string, unknown> | null,
            weightField,
            (f.geometry as { type?: string } | null)?.type,
          ),
        })),
      );
    }
    return null;
  }, [data, useBinaryPath, layerStyle, weightField, extentFiltered]);

  const layer = useMemo(() => {
    if (useBinaryPath && binaryData) {
      return createLODLayer(datasetId, binaryData, lodMode, color, filterRange, temporalField, {
        opacity,
        width,
      });
    }

    // === GeoJSON path (small datasets, polygons, lines) ===
    if (!data || !data.is_spatial) return null;
    const rawGeojson = data.data as GeoJSONFeatureCollection;
    if (!rawGeojson?.features?.length) return null;

    const geojson = extentFiltered ?? rawGeojson;

    // Same rule as the binary path (lod-layer-factory): the timeline's field is
    // global, so a layer without that column has no parsed timestamps (minMs 0)
    // and must stay unfiltered, or every feature falls outside the range.
    const hasTemporalFilter =
      !!temporalFilter && temporalFilter.minMs > 0 && !!temporalField && !!filterRange;

    if (layerStyle === "heatmap") {
      const points = heatSources?.points ?? [];
      if (!points.length) return null;
      // GPU density surface: weights sum where points overlap, so the ramp
      // shows concentration rather than one circle per feature.
      return new HeatmapLayer({
        id: `dataset-${datasetId}-heatmap`,
        data: points,
        pickable: false,
        opacity: opacity ?? 1,
        getPosition: (d: { position: [number, number] }) => d.position,
        getWeight: (d: { weight: number }) => d.weight,
        aggregation: "SUM",
        radiusPixels: HEATMAP_RADIUS_PIXELS,
        intensity: 1,
        threshold: 0.05,
        colorRange: HEATMAP_COLOR_RANGE,
      } as Record<string, unknown>);
    }

    const highlightState = (
      f: { id?: string | number; properties?: Record<string, unknown> },
    ): "selected" | "hovered" | "none" => {
      const fid = resolveFeatureId(f);
      if (!fid) return "none";
      if (isFeatureSelected(selectedFeatureIds, datasetId, fid)) return "selected";
      if (isFeatureHovered(hoveredFeatureId, datasetId, fid)) return "hovered";
      return "none";
    };

    const baseColorOf = (f: { properties?: Record<string, unknown> }) =>
      colorScale && colorField ? colorScale.colorOf((f.properties ?? {})[colorField]) : color;

    return new GeoJsonLayer({
      id: `dataset-${datasetId}`,
      data: geojson,
      dataComparator: (newData: GeoJSONFeatureCollection, oldData: GeoJSONFeatureCollection) =>
        newData === oldData,
      pickable: true,
      stroked: true,
      filled: true,
      pointType: "circle",
      opacity: opacity ?? 1,
      // Always attach the extension and toggle filterEnabled: deck.gl builds a
      // layer's shaders once, so an extension added to an existing layer id
      // later (when the timeline sets a time field) is silently ignored.
      extensions: [dataFilterExtension],
      // Keep this a function: a constant (0) becomes a 1-element constant
      // attribute that deck.gl does not rebuild when the prop later turns
      // into a function, so the filter would never see per-feature values.
      getFilterValue: (_f: unknown, { index }: { index: number }) =>
        hasTemporalFilter ? temporalFilter.values[index] : 0,
      filterRange: filterRange ?? [0, 0],
      filterEnabled: hasTemporalFilter,
      getFillColor: (f: { id?: string | number; geometry?: { type?: string }; properties?: Record<string, unknown> }) => {
        if (isBoundaryLayer) {
          const geomType = f.geometry?.type;
          if (geomType === "Polygon" || geomType === "MultiPolygon") {
            const c = baseColorOf(f);
            return [c[0], c[1], c[2], 0];
          }
        }
        switch (highlightState(f)) {
          case "selected":
            return [255, 200, 0, 220];
          case "hovered":
            return [255, 255, 255, 160];
          default:
            return baseColorOf(f);
        }
      },
      getLineColor: (f: { id?: string | number; properties?: Record<string, unknown> }) => {
        switch (highlightState(f)) {
          case "selected":
            return [255, 200, 0, 255];
          case "hovered":
            return [255, 255, 255, 255];
          default:
            return baseColorOf(f);
        }
      },
      // A set width is pixels for both lines and point radius; otherwise the
      // historical meters-based sizes clamped to a pixel range.
      getLineWidth: (f: { id?: string | number; properties?: Record<string, unknown> }) =>
        (width ?? 2) + (highlightState(f) === "none" ? 0 : 1),
      ...(width !== undefined
        ? {
            lineWidthUnits: "pixels",
            lineWidthMinPixels: 0,
            pointRadiusUnits: "pixels",
            getPointRadius: width,
            pointRadiusMinPixels: 0,
            pointRadiusMaxPixels: 100,
          }
        : {
            lineWidthMinPixels: 2,
            getPointRadius: 6,
            pointRadiusMinPixels: 3,
            pointRadiusMaxPixels: 20,
          }),
      updateTriggers: {
        // isBoundaryLayer belongs here because getFillColor READS it. deck.gl
        // only recomputes an accessor's buffer when its trigger value changes —
        // a fresh closure is ignored, since accessors are new objects every
        // render. Points and boundaries share the layer id (`dataset-${id}`), so
        // switching style is diffed as an update, and without this the analyst
        // picks "Boundaries" and keeps the opaque fill until some unrelated
        // hover invalidates the trigger. (Heatmap escapes this only because it
        // returns a different layer id.)
        // colorScale likewise: switching color_field keeps the layer id, and
        // so does recoloring the layer (color).
        getFillColor: [selectedFeatureIds, hoveredFeatureId, isBoundaryLayer, colorScale, color],
        getLineColor: [selectedFeatureIds, hoveredFeatureId, colorScale, color],
        getLineWidth: [selectedFeatureIds, hoveredFeatureId, width],
        getPointRadius: [width],
        getFilterValue: [temporalField, temporalFilter, hasTemporalFilter],
      },
      // deck.gl v9 accessor types require Feature<Geometry> but we use
      // Record<string, unknown> for dynamic property access. Cast narrowly
      // here rather than typing every accessor to satisfy the generic.
    } as Record<string, unknown>);
  }, [data, datasetId, color, selectedFeatureIds, hoveredFeatureId, layerStyle, weightField,
    colorField, colorScale, temporalFilter, filterRange, temporalField, useBinaryPath, binaryData,
    lodMode, extentFiltered, heatSources, opacity, width]);

  // Optional text labels from a column, drawn above the features. Built from
  // every loaded feature (labels are only offered on the GeoJSON path).
  const labelLayer = useMemo(() => {
    if (!labelField || useBinaryPath || layerStyle === "heatmap") return null;
    if (!data || !data.is_spatial) return null;
    const features = (data.data as GeoJSONFeatureCollection)?.features;
    if (!features?.length) return null;
    const labels = buildLayerLabels(features, labelField);
    if (!labels.length) return null;
    return new TextLayer({
      id: `dataset-${datasetId}-labels`,
      data: labels,
      pickable: false,
      opacity: opacity ?? 1,
      getPosition: (d: { position: [number, number] }) => d.position,
      getText: (d: { text: string }) => d.text,
      getSize: 11,
      getColor: [33, 33, 33, 255],
      getPixelOffset: [0, -10],
      fontSettings: { sdf: true },
      outlineWidth: 3,
      outlineColor: [255, 255, 255, 230],
      characterSet: "auto",
      parameters: { depthTest: false },
    } as Record<string, unknown>);
  }, [labelField, useBinaryPath, layerStyle, data, datasetId, opacity]);

  // Heatmap polygons: translucent unstroked fills blended additively, so where
  // zones overlap the alpha adds up and the area reads hotter. One hue, and
  // additive blending brightens rather than walking the full blue → red ramp.
  const areaLayer = useMemo(() => {
    const areas = heatSources?.areas;
    if (!areas?.length) return null;
    const maxWeight = Math.max(...areas.map((a) => a.weight), Number.MIN_VALUE);
    return new GeoJsonLayer({
      id: `dataset-${datasetId}-heatmap-areas`,
      data: {
        type: "FeatureCollection",
        features: areas.map((a) => ({
          type: "Feature",
          geometry: a.geometry,
          properties: { weight: a.weight },
        })),
      },
      pickable: false,
      stroked: false,
      filled: true,
      opacity: opacity ?? 1,
      getFillColor: (f: { properties: { weight: number } }) => [
        ...HEATMAP_AREA_RGB,
        Math.round((255 * HEATMAP_AREA_ALPHA * f.properties.weight) / maxWeight),
      ],
      parameters: HEATMAP_ADDITIVE_BLEND,
    } as Record<string, unknown>);
  }, [heatSources, datasetId, opacity]);

  const deckLayers = useMemo<DatasetDeckLayer[] | null>(() => {
    const layers = [areaLayer, layer, labelLayer].filter((l): l is DatasetDeckLayer => !!l);
    return layers.length ? layers : null;
  }, [areaLayer, layer, labelLayer]);

  // Features handed to the deck layer: all decoded binary rows (camera culling
  // is a render optimisation, the visible bounds are reported separately), the
  // heatmap's features (not its samples), or the GeoJSON features inside the spatial extent.
  // Features the GPU time filter hides are still counted. Null until loaded.
  const drawnCount = useMemo<number | null>(() => {
    if (dataPending) return null;
    if (useBinaryPath) return fullBinaryData?.length ?? null;
    if (layerStyle === "heatmap") return heatSources?.featuresDrawn ?? 0;
    return extentFiltered?.features.length ?? featureCount;
  }, [dataPending, useBinaryPath, fullBinaryData, heatSources, layerStyle, extentFiltered, featureCount]);

  // What this layer loaded and drew, for the agent's view of the map.
  useReportLayerRuntime(viewportId, datasetId, {
    featureCount: dataPending ? null : (fullBinaryData?.length ?? featureCount),
    drawnCount,
    truncated: !!data?.pagination?.has_more && !fullBinaryData,
    loading: dataPending || (wantBinaryPath && arrowPending && !arrowError),
    color: rgbaToHex(color),
    title: data?.metadata?.title ?? null,
  });

  // Report layers to parent — deferred to after mount via rAF
  const prevLayerRef = useRef<DatasetDeckLayer[] | null | undefined>(undefined);
  if (prevLayerRef.current !== deckLayers) {
    prevLayerRef.current = deckLayers;
    requestAnimationFrame(() => onLayerReady(datasetId, deckLayers));
  }

  // Report the legend to parent — deferred to after mount via rAF
  const prevLegendRef = useRef<CategoryColorScale | null | undefined>(undefined);
  if (prevLegendRef.current !== colorScale) {
    prevLegendRef.current = colorScale;
    requestAnimationFrame(() => onLegendReady(datasetId, colorScale));
  }

  // Compute bounding box as derived data (useMemo, not useEffect)
  const bounds = useMemo<[[number, number], [number, number]] | null>(() => {
    if (!data || !data.is_spatial) return null;
    const geojson = data.data as GeoJSONFeatureCollection;
    if (!geojson?.features?.length) return null;
    let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
    const visitCoord = (lon: number, lat: number) => {
      if (lon >= -180 && lon <= 180 && lat >= -90 && lat <= 90) {
        if (lon < minLon) minLon = lon;
        if (lon > maxLon) maxLon = lon;
        if (lat < minLat) minLat = lat;
        if (lat > maxLat) maxLat = lat;
      }
    };
    for (const f of geojson.features) {
      const g = f.geometry as { type?: string; coordinates?: unknown };
      if (!g?.coordinates) continue;
      switch (g.type) {
        case "Point":
          { const c = g.coordinates as number[]; visitCoord(c[0], c[1]); }
          break;
        case "MultiPoint":
        case "LineString":
          for (const c of g.coordinates as number[][]) visitCoord(c[0], c[1]);
          break;
        case "MultiLineString":
        case "Polygon":
          for (const ring of g.coordinates as number[][][])
            for (const c of ring) visitCoord(c[0], c[1]);
          break;
        case "MultiPolygon":
          for (const poly of g.coordinates as number[][][][])
            for (const ring of poly)
              for (const c of ring) visitCoord(c[0], c[1]);
          break;
      }
    }
    if (minLon < Infinity) return [[minLon, minLat], [maxLon, maxLat]];
    return null;
  }, [data]);

  // Report bounds to parent — deferred to after mount via rAF
  const prevBoundsRef = useRef<[[number, number], [number, number]] | null | undefined>(undefined);
  if (prevBoundsRef.current !== bounds) {
    prevBoundsRef.current = bounds;
    requestAnimationFrame(() => onBoundsReady(datasetId, bounds));
  }

  return null;
}

export function MapViewport(props: ViewportProps) {
  if (!webgl2Supported) {
    return (
      <div className="flex items-center justify-center w-full h-full bg-background text-content-secondary">
        <div className="text-center max-w-md px-4">
          <p className="text-sm font-medium mb-2">WebGL is not enabled</p>
          <p className="text-xs text-content-tertiary leading-relaxed">
            The map requires WebGL. Enable hardware acceleration in your browser
            settings, then visit your browser&apos;s flags page to ensure WebGL is
            enabled: <span className="font-mono text-content-secondary">chrome://flags</span> (Chrome),{" "}
            <span className="font-mono text-content-secondary">edge://flags</span> (Edge), or{" "}
            <span className="font-mono text-content-secondary">about:config</span> (Firefox).
          </p>
        </div>
      </div>
    );
  }
  return <MapViewportInner {...props} />;
}

function MapViewportInner({ id, state: vpState }: ViewportProps) {
  // Per-map presentation state: this viewport's own layers + camera,
  // persisted under its layout node (legacy `mapView` cameras are
  // normalized by the reader).
  const mapState = useMemo(() => readMapStateFromRecord(vpState), [vpState]);
  const [viewState, setViewState] = useState<MapViewState>(() => ({
    ...INITIAL_VIEW,
    ...mapState.camera,
  }));

  // Persist camera during debounced interaction and on unmount
  const viewStateRef = useRef(viewState);
  viewStateRef.current = viewState; // eslint-disable-line react-hooks/refs -- syncing ref for unmount persist
  const setMapCamera = useViewportStore((s) => s.setMapCamera);
  const persistCamera = usePersistCamera(id, viewStateRef, setMapCamera);

  // Debounced viewport state for downstream consumers (spatial indexing, etc.)
  // Updates 200ms after the user stops panning/zooming.
  const [settledViewState, setSettledViewState] = useState<MapViewState>(INITIAL_VIEW);
  const debouncedSetSettled = useMemo(
    () => debounce((vs: MapViewState) => setSettledViewState(vs), 200),
    [],
  );
  // Approximate viewport bounds from settled view state for spatial culling
  const viewportBounds = useMemo<ViewportBoundsState | null>(() => {
    const { longitude, latitude, zoom } = settledViewState;
    if (zoom <= 0) return null;
    // Approximate degrees visible at this zoom level
    const latSpan = 180 / Math.pow(2, zoom);
    const lonSpan = 360 / Math.pow(2, zoom);
    // Add 20% buffer to prevent popping at edges during pan
    const buffer = 1.2;
    return {
      west: longitude - (lonSpan * buffer) / 2,
      east: longitude + (lonSpan * buffer) / 2,
      south: latitude - (latSpan * buffer) / 2,
      north: latitude + (latSpan * buffer) / 2,
    };
  }, [settledViewState]);
  const [datasetLayers, setDatasetLayers] = useState<Record<string, DatasetDeckLayer[] | null>>({});
  const [datasetBounds, setDatasetBounds] = useState<Record<string, [[number, number], [number, number]] | null>>({});
  const [datasetLegends, setDatasetLegends] = useState<Record<string, CategoryColorScale | null>>({});
  // This map's own layers, in render order. Every layer stays in the Layers
  // panel; a hidden one (visible: false) is not drawn, fitted or in the legend.
  const mapLayers = mapState.layers;
  const activeDatasetIds = useMemo(
    () => mapLayers.filter(isLayerVisible).map((l) => l.datasetId),
    [mapLayers],
  );

  const setSelection = useSelectionStore((s) => s.setSelection);
  const setHoveredFeature = useSelectionStore((s) => s.setHoveredFeature);
  const hoveredFeatureId = useSelectionStore((s) => s.hoveredFeatureId);
  const mapView = useSelectionStore((s) => s.mapView);
  const clearMapView = useSelectionStore((s) => s.clearMapView);

  // Pending fit_to_data — deferred until bounds are available
  const pendingFitRef = useRef(false);
  const deckRef = useRef<HTMLDivElement>(null);
  // Size, live camera and visible bounds, for the agent's view of the map.
  const reportView = useReportMapView(id, viewStateRef, deckRef);

  /**
   * Frame the map on a geographic extent.
   *
   * With no argument, fits the union of the active datasets' bounds (the
   * fit_to_data path). With an explicit `[[minLon,minLat],[maxLon,maxLat]]`
   * argument, frames exactly that box
   */
  const fitToBounds = useCallback(
    (bounds?: [[number, number], [number, number]]) => {
      let minLon = Infinity,
        minLat = Infinity,
        maxLon = -Infinity,
        maxLat = -Infinity;
      if (bounds) {
        [[minLon, minLat], [maxLon, maxLat]] = bounds;
      } else {
        for (const id of activeDatasetIds) {
          const b = datasetBounds[id];
          if (b) {
            minLon = Math.min(minLon, b[0][0]);
            minLat = Math.min(minLat, b[0][1]);
            maxLon = Math.max(maxLon, b[1][0]);
            maxLat = Math.max(maxLat, b[1][1]);
          }
        }
      }
      if (
        !Number.isFinite(minLon) ||
        !Number.isFinite(minLat) ||
        !Number.isFinite(maxLon) ||
        !Number.isFinite(maxLat)
      ) {
        return false;
      }

      const centerLon = (minLon + maxLon) / 2;
      const centerLat = (minLat + maxLat) / 2;
      const width = deckRef.current?.clientWidth || 800;
      const height = deckRef.current?.clientHeight || 600;

      let longitude = centerLon;
      let latitude = centerLat;
      let zoom = 12;
      const hasArea = maxLon > minLon && maxLat > minLat;
      if (hasArea) {
        try {
          const fitted = new WebMercatorViewport({ width, height }).fitBounds(
            [
              [minLon, minLat],
              [maxLon, maxLat],
            ],
            // Padding keeps points off the pane edge; capping zoom avoids a
            // dizzying close-in on a tiny extent.
            { padding: 40, maxZoom: 16 },
          );
          longitude = fitted.longitude;
          latitude = fitted.latitude;
          zoom = fitted.zoom;
        } catch {
          // fitBounds throws on non-finite/degenerate input — keep the
          // center + fallback zoom computed above.
        }
      }

      setViewState((prev) => ({
        ...prev,
        longitude,
        latitude,
        zoom,
        transitionDuration: 1500,
        // Explicit interpolator so the fit-to-data glide runs on a controlled
        // viewState without waiting for a pointer event (see use-map-navigation).
        transitionInterpolator: new FlyToInterpolator({ speed: 1.2 }),
      }));
      pendingFitRef.current = false;
      return true;
    },
    [activeDatasetIds, datasetBounds],
  );

  // Camera commands are addressed by their producer (lib/store/map-target.ts
  // resolves the target map), so this map only takes the ones naming it.
  const effectiveMapView = mapView?.viewportId === id ? mapView : null;

  useMapNavigation({ mapView: effectiveMapView, clearMapView, fitToBounds, pendingFitRef, setViewState, datasetBounds, activeDatasetIds });

  const activeDrawMode = useAnnotationsStore((s) => s.activeDrawMode);
  const drawingInProgress = useAnnotationsStore((s) => s.drawingInProgress);
  const setDrawingInProgress = useAnnotationsStore((s) => s.setDrawingInProgress);
  const addAnnotation = useAnnotationsStore((s) => s.addAnnotation);
  const setDrawMode = useAnnotationsStore((s) => s.setDrawMode);

  const isDrawing = activeDrawMode !== "select";

  // Reactive theme (not a one-time read of <html>'s class): toggling light/dark
  // re-renders the map, which swaps `mapStyle` and so reloads the basemap.
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";

  const { basemapStyle, basemapStyleDark } = useRuntimeConfig();
  const mapStyle = basemapStyle || DEFAULT_MAP_STYLE;
  const mapStyleDark = basemapStyleDark || DEFAULT_MAP_STYLE_DARK;

  const resolvedMapStyle = useRewrittenMapStyle(isDark ? mapStyleDark : mapStyle);

  const handleClick = useCallback(
    (info: PickingInfo) => {
      if (isDrawing && info.coordinate) {
        const [lon, lat] = info.coordinate;
        const point = [lon, lat];

        if (activeDrawMode === "marker") {
          addAnnotation({
            id: `ann-${Date.now()}`,
            type: "marker",
            coordinates: point,
            color: ANNOTATION_COLORS.marker,
            opacity: 1,
            createdAt: new Date().toISOString(),
            source: "user",
          });
          setDrawMode("select");
          return;
        }

        if (activeDrawMode === "rectangle") {
          if (!drawingInProgress) {
            // First corner
            setDrawingInProgress([point]);
          } else {
            // Second corner → complete rectangle
            const [sw] = drawingInProgress;
            const ne = point;
            addAnnotation({
              id: `ann-${Date.now()}`,
              type: "rectangle",
              coordinates: [sw, [ne[0], sw[1]], ne, [sw[0], ne[1]]],
              color: ANNOTATION_COLORS.rectangle,
              opacity: 0.3,
              createdAt: new Date().toISOString(),
              source: "user",
            });
            setDrawingInProgress(null);
            setDrawMode("select");
          }
          return;
        }

        // Polygon, line, lasso, freehand: accumulate points
        const current = drawingInProgress ?? [];
        setDrawingInProgress([...current, point]);
        return;
      }

      if (info.object) {
        const featureId = resolveFeatureId(info.object);
        if (featureId) {
          const layerId = info.layer?.id ?? "";
          const dsId = layerId.replace(/^dataset-/, "");
          setSelection([namespacedFeatureKey(dsId, featureId)]);
        } else {
          console.warn(
            "Picked feature has no resolvable ID. " +
            "Dataset layer: %s, object: %o",
            info.layer?.id,
            info.object,
          );
        }
      } else {
        setSelection([]);
      }
    },
    [setSelection, isDrawing, activeDrawMode, drawingInProgress, addAnnotation, setDrawingInProgress, setDrawMode],
  );

  // Double-click to finish polygon/line/lasso/freehand
  const handleDoubleClick = useCallback(() => {
    if (!isDrawing || !drawingInProgress || drawingInProgress.length < 2) return;

    const type = activeDrawMode === "lasso" ? "polygon" : activeDrawMode as "polygon" | "line" | "freehand";

    addAnnotation({
      id: `ann-${Date.now()}`,
      type,
      coordinates: drawingInProgress,
      color: type === "line" ? ANNOTATION_COLORS.line : ANNOTATION_COLORS.rectangle,
      opacity: type === "line" ? 1 : 0.3,
      createdAt: new Date().toISOString(),
      source: "user",
    });

    // If lasso mode, also select features within the polygon
    if (activeDrawMode === "lasso") {
      // TODO: spatial intersection with dataset features
    }

    setDrawingInProgress(null);
    setDrawMode("select");
  }, [isDrawing, drawingInProgress, activeDrawMode, addAnnotation, setDrawingInProgress, setDrawMode]);

  const handleHover = useMemo(
    () => throttle((info: PickingInfo) => {
      if (info.object) {
        const featureId = resolveFeatureId(info.object);
        if (featureId) {
          const layerId = info.layer?.id ?? "";
          const dsId = layerId.replace(/^dataset-/, "");
          setHoveredFeature(namespacedFeatureKey(dsId, featureId));
        } else {
          console.warn(
            "Hovered feature has no resolvable ID. " +
            "Dataset layer: %s",
            info.layer?.id,
          );
          setHoveredFeature(null);
        }
      } else {
        setHoveredFeature(null);
      }
    }, 60),
    [setHoveredFeature],
  );

  // Guard: child DatasetLayerProvider reports layers/bounds via rAF which may
  // fire before this component mounts. Buffer updates until mounted.
  const mountedRef = useRef(false);
  const pendingLayersRef = useRef<[string, DatasetDeckLayer[] | null][]>([]);
  const pendingBoundsRef = useRef<[string, [[number, number], [number, number]] | null][]>([]);
  const pendingLegendsRef = useRef<[string, CategoryColorScale | null][]>([]);

  const containerRef = useCallback((node: HTMLDivElement | null) => {
    deckRef.current = node;
    // deck.gl makes its events root a tab stop (for arrow-key panning) but
    // gives it no role or name, so a screen reader lands on an anonymous element.
    const eventsRoot = node?.querySelector(".deck-events-root");
    if (eventsRoot) {
      eventsRoot.setAttribute("role", "application");
      eventsRoot.setAttribute("aria-label", "Map controls: arrow keys pan, plus and minus zoom");
    }
    if (node && !mountedRef.current) {
      mountedRef.current = true;
      if (pendingLayersRef.current.length > 0) {
        setDatasetLayers((prev) => {
          const next = { ...prev };
          for (const [id, layer] of pendingLayersRef.current) next[id] = layer;
          return next;
        });
        pendingLayersRef.current = [];
      }
      if (pendingBoundsRef.current.length > 0) {
        setDatasetBounds((prev) => {
          const next = { ...prev };
          for (const [id, bounds] of pendingBoundsRef.current) next[id] = bounds;
          return next;
        });
        pendingBoundsRef.current = [];
      }
      if (pendingLegendsRef.current.length > 0) {
        setDatasetLegends((prev) => {
          const next = { ...prev };
          for (const [id, scale] of pendingLegendsRef.current) next[id] = scale;
          return next;
        });
        pendingLegendsRef.current = [];
      }
    }
  }, []);

  const handleLayerReady = useCallback((id: string, layer: DatasetDeckLayer[] | null) => {
    if (mountedRef.current) {
      setDatasetLayers((prev) => ({ ...prev, [id]: layer }));
    } else {
      pendingLayersRef.current.push([id, layer]);
    }
  }, []);

  const handleLegendReady = useCallback((id: string, scale: CategoryColorScale | null) => {
    if (mountedRef.current) {
      setDatasetLegends((prev) => ({ ...prev, [id]: scale }));
    } else {
      pendingLegendsRef.current.push([id, scale]);
    }
  }, []);

  const handleBoundsReady = useCallback((id: string, bounds: [[number, number], [number, number]] | null) => {
    if (mountedRef.current) {
      setDatasetBounds((prev) => ({ ...prev, [id]: bounds }));
    } else {
      pendingBoundsRef.current.push([id, bounds]);
    }
  }, []);

  const annotations = useAnnotationsStore((s) => s.annotations);

  const annotationLayer = useMemo(() => {
    if (annotations.length === 0) return null;

    const features = annotations.map((ann) => {
      if (ann.type === "marker" && Array.isArray(ann.coordinates[0]) === false) {
        return {
          type: "Feature" as const,
          properties: { id: ann.id, label: ann.label, color: ann.color, annotationType: ann.type },
          geometry: { type: "Point" as const, coordinates: ann.coordinates as number[] },
        };
      }
      if (ann.type === "line") {
        return {
          type: "Feature" as const,
          properties: { id: ann.id, label: ann.label, color: ann.color, annotationType: ann.type },
          geometry: { type: "LineString" as const, coordinates: ann.coordinates as number[][] },
        };
      }
      // polygon, rectangle, circle, freehand → Polygon
      const coords = ann.coordinates as number[][];
      const closed = coords.length > 0 && (coords[0][0] !== coords[coords.length - 1]?.[0] || coords[0][1] !== coords[coords.length - 1]?.[1])
        ? [...coords, coords[0]]
        : coords;
      return {
        type: "Feature" as const,
        properties: { id: ann.id, label: ann.label, color: ann.color, annotationType: ann.type, opacity: ann.opacity },
        geometry: { type: "Polygon" as const, coordinates: [closed] },
      };
    });

    return new GeoJsonLayer({
      id: "annotations",
      data: { type: "FeatureCollection", features },
      pickable: true,
      stroked: true,
      filled: true,
      pointType: "circle",
      getFillColor: (f: Record<string, unknown>) => {
        const props = f.properties as Record<string, unknown> | undefined;
        return hexToRgba(
          (props?.color as string) || ANNOTATION_COLORS.default,
          (props?.opacity as number) ?? 0.3,
        );
      },
      getLineColor: (f: Record<string, unknown>) => {
        const props = f.properties as Record<string, unknown> | undefined;
        return hexToRgba(
          (props?.color as string) || ANNOTATION_COLORS.default,
          220 / 255,
        );
      },
      getLineWidth: 2,
      lineWidthUnits: "pixels" as const,
      getPointRadius: 8,
      pointRadiusMinPixels: 4,
      pointRadiusUnits: "pixels" as const,
      // deck.gl v9 accessor types — see note on dataset GeoJsonLayer above
    } as Record<string, unknown>);
  }, [annotations]);

  const drawingLayer = useMemo(() => {
    if (!drawingInProgress || drawingInProgress.length === 0) return null;

    if (drawingInProgress.length === 1) {
      return new GeoJsonLayer({
        id: "drawing-in-progress",
        data: {
          type: "FeatureCollection",
          features: [{
            type: "Feature",
            properties: {},
            geometry: { type: "Point", coordinates: drawingInProgress[0] },
          }],
        },
        pickable: false,
        getPointRadius: 4,
        pointRadiusUnits: "pixels" as const,
        getFillColor: [59, 130, 246, 200],
        // deck.gl v9 data prop types — see note on dataset GeoJsonLayer above
      } as Record<string, unknown>);
    }

    // Multiple points — show as a line (polygon closes on double-click)
    return new GeoJsonLayer({
      id: "drawing-in-progress",
      data: {
        type: "FeatureCollection",
        features: [{
          type: "Feature",
          properties: {},
          geometry: { type: "LineString", coordinates: drawingInProgress },
        }],
      },
      pickable: false,
      stroked: true,
      getLineColor: [59, 130, 246, 200],
      getLineWidth: 2,
      lineWidthUnits: "pixels" as const,
      getPointRadius: 3,
      pointRadiusUnits: "pixels" as const,
      // deck.gl v9 data prop types — see note on dataset GeoJsonLayer above
    } as Record<string, unknown>);
  }, [drawingInProgress]);

  const spatialExtent = useSelectionStore((s) => s.spatialExtent);
  const spatialExtentVisible = useSelectionStore((s) => s.spatialExtentVisible);
  const datasetExtentOverlay = useSelectionStore((s) => s.datasetExtentOverlay);
  const setSpatialExtent = useSelectionStore((s) => s.setSpatialExtent);
  const setDatasetExtentOverlay = useSelectionStore((s) => s.setDatasetExtentOverlay);

  const layers = useMemo(() => {
    // Map-local order: the layers array IS the render order.
    // A hidden layer stays in the array as a `visible: false` clone instead of
    // being dropped. Dropping it makes deck.gl finalize the cached instance,
    // and the provider (still mounted, data unchanged) hands that same
    // finalized instance back on re-show, which deck.gl refuses to
    // re-initialize, so the layer never draws again until a reload.
    const allLayers: DatasetDeckLayer[] = mapLayers.flatMap((l) => {
      const deckLayers = datasetLayers[l.datasetId] ?? [];
      if (isLayerVisible(l)) return deckLayers;
      return deckLayers.map((d) => d.clone({ visible: false }) as DatasetDeckLayer);
    });
    if (annotationLayer) allLayers.push(annotationLayer);
    if (drawingLayer) allLayers.push(drawingLayer);
    return allLayers;
  }, [mapLayers, datasetLayers, annotationLayer, drawingLayer]);
  const readyDatasetLayerCount = useMemo(
    () => activeDatasetIds.filter((datasetId) => datasetLayers[datasetId] != null).length,
    [activeDatasetIds, datasetLayers],
  );
  const renderedLayerCountRef = useRef(0);
  const [renderedDatasetLayerCount, setRenderedDatasetLayerCount] = useState(0);
  const handleAfterRender = useCallback(() => {
    if (renderedLayerCountRef.current === readyDatasetLayerCount) return;
    renderedLayerCountRef.current = readyDatasetLayerCount;
    setRenderedDatasetLayerCount(readyDatasetLayerCount);
  }, [readyDatasetLayerCount]);

  // The agent's ui.snapshot(): register this map's canvases and a "settled"
  // check, so a capture waits for the changes an earlier action made.
  const { deckRef: deckInstanceRef, mapRef: mapInstanceRef } = useMapSnapshotCapturer(id, {
    viewState,
    expectedLayers: activeDatasetIds.length,
    readyLayers: readyDatasetLayerCount,
    renderedLayers: renderedDatasetLayerCount,
    pendingFitRef,
  });

  const cursorStyle = isDrawing ? "crosshair" : hoveredFeatureId ? "pointer" : "grab";
  const [layersPanelOpen, setLayersPanelOpen] = useState(false);
  const autoColorOf = useCallback(
    (index: number) => LAYER_COLORS[index % LAYER_COLORS.length],
    [],
  );
  const legendLayers = useMemo<MapLegendLayer[]>(
    () =>
      activeDatasetIds.flatMap((dsId) => {
        const scale = datasetLegends[dsId];
        return scale ? [{ datasetId: dsId, label: dsId.slice(0, 12), scale }] : [];
      }),
    [activeDatasetIds, datasetLegends],
  );

  return (
    <div
      ref={containerRef}
      data-map-ready-layer-count={readyDatasetLayerCount}
      data-map-rendered-layer-count={renderedDatasetLayerCount}
      style={{ position: "relative", width: "100%", height: "100%" }}
    >
      {layersPanelOpen && mapLayers.length > 0 && (
        <MapLayersPanel viewportId={id} layers={mapLayers} autoColorOf={autoColorOf} />
      )}

      {mapLayers.length > 0 && (
        <button
          onClick={() => setLayersPanelOpen(!layersPanelOpen)}
          className={`absolute top-2 z-30 text-[9px] font-medium px-2 py-1 rounded bg-card/90 backdrop-blur-sm shadow-sm transition-colors ${
            layersPanelOpen ? "left-[268px] text-primary-text" : "left-2 text-content-secondary hover:text-foreground"
          }`}
        >
          Layers ({mapLayers.length})
        </button>
      )}

      {/* Invisible components that fetch data and produce layers */}
      {mapLayers.map((layer, i) => (
        <DatasetLayerProvider
          key={layer.datasetId}
          viewportId={id}
          datasetId={layer.datasetId}
          rawStyle={layer.style}
          colorIndex={i}
          appearance={layerAppearance(layer)}
          zoom={viewState.zoom}
          viewportBounds={viewportBounds}
          onLayerReady={handleLayerReady}
          onBoundsReady={handleBoundsReady}
          onLegendReady={handleLegendReady}
        />
      ))}

      {/* onDblClick + deviceProps: valid Deck props omitted from v9 React types — spread to bypass JSX type check */}
      <DeckGL
        ref={deckInstanceRef}
        viewState={viewState}
        onViewStateChange={({ viewState: vs }) => {
          const next = vs as MapViewState;
          setViewState(next);
          debouncedSetSettled(next);
          reportView();
          // Persist camera during interaction (debounced), not only unmount
          persistCamera({
            longitude: next.longitude,
            latitude: next.latitude,
            zoom: next.zoom,
            pitch: next.pitch,
            bearing: next.bearing,
          });
        }}
        controller={isDrawing ? { doubleClickZoom: false, dragPan: !drawingInProgress } : true}
        layers={layers}
        onAfterRender={handleAfterRender}
        onClick={handleClick}
        onHover={handleHover}
        getTooltip={({ object }: PickingInfo) => {
          if (!object || isDrawing) return null;
          const fid = resolveFeatureId(object);
          if (!fid) return null;
          const props = (object.properties ?? object) as Record<string, unknown>;
          const entries = Object.entries(props)
            .filter(([k, v]) => k !== "geometry" && v != null && k !== "__geometry_json")
            .slice(0, 5);
          if (entries.length === 0) return null;
          const lines = entries.map(([k, v]) => {
            const val = typeof v === "object" ? JSON.stringify(v) : String(v);
            // Keys and values are dataset content: escape them, since deck.gl
            // assigns `html` to innerHTML. Truncate first so no entity is cut.
            const shown = val.length > 40 ? val.slice(0, 37) + "…" : val;
            return `<b>${escapeHtml(k)}</b>: ${escapeHtml(shown)}`;
          });
          return { html: `<div style="font-size:11px;line-height:1.4;max-width:260px">${lines.join("<br/>")}</div>`, style: { backgroundColor: "var(--color-card, #1d1b1a)", color: "var(--color-foreground, #e5e3e1)", padding: "6px 8px", borderRadius: "4px", border: "1px solid var(--color-subtle, #333)" } };
        }}
        getCursor={() => cursorStyle}
        style={{ position: "absolute", top: "0", left: "0", width: "100%", height: "100%" }}
        {...({
          onDblClick: handleDoubleClick,
          // preserveDrawingBuffer keeps the last frame readable for ui.snapshot().
          // Deliberate: reading inside a render callback would need MapLibre
          // and deck.gl frames to line up in one task; the retained buffer
          // costs one extra copy per frame, small next to a deck.gl redraw.
          deviceProps: { type: "webgl", webgl: { preserveDrawingBuffer: true } },
        } as Record<string, unknown>)}
      >
        <Map
          ref={mapInstanceRef}
          mapLib={maplibregl}
          canvasContextAttributes={{ preserveDrawingBuffer: true }}
          mapStyle={resolvedMapStyle as string}
          attributionControl={false}
          style={{ width: "100%", height: "100%", background: isDark ? "#1d1b1a" : "#fafaf8" }}
        />
      </DeckGL>

      {(datasetExtentOverlay || (spatialExtent && spatialExtentVisible)) && (() => {
        const w = (viewState as Record<string, unknown>).width as number || 800;
        const h = (viewState as Record<string, unknown>).height as number || 600;
        const vp = new WebMercatorViewport({ ...viewState, width: w, height: h });

        type Edge = "w" | "e" | "n" | "s" | "nw" | "ne" | "sw" | "se";
        const handleDrag = (edge: Edge) => (e: React.PointerEvent) => {
          e.preventDefault();
          e.stopPropagation();
          const el = e.currentTarget as HTMLElement;
          el.setPointerCapture(e.pointerId);
          const container = el.closest("[style*='position: relative']") as HTMLElement;
          const startExtent = { ...spatialExtent! };

          const onMove = (ev: PointerEvent) => {
            const rect = container?.getBoundingClientRect() ?? { left: 0, top: 0 };
            const mx = ev.clientX - rect.left;
            const my = ev.clientY - rect.top;
            const [lon, lat] = vp.unproject([mx, my]);
            const next = { ...useSelectionStore.getState().spatialExtent ?? startExtent };

            if (edge.includes("w")) next.west = Math.min(lon, next.east - 0.001);
            if (edge.includes("e")) next.east = Math.max(lon, next.west + 0.001);
            if (edge.includes("n")) next.north = Math.max(lat, next.south + 0.001);
            if (edge.includes("s")) next.south = Math.min(lat, next.north - 0.001);

            setSpatialExtent(next);
          };

          const onUp = () => {
            el.releasePointerCapture(e.pointerId);
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
          };
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
        };

        const handles: { edge: Edge; cursor: string; style: React.CSSProperties }[] = [
          { edge: "n", cursor: "ns-resize", style: { top: -3, left: "10%", right: "10%", height: 6 } },
          { edge: "s", cursor: "ns-resize", style: { bottom: -3, left: "10%", right: "10%", height: 6 } },
          { edge: "w", cursor: "ew-resize", style: { left: -3, top: "10%", bottom: "10%", width: 6 } },
          { edge: "e", cursor: "ew-resize", style: { right: -3, top: "10%", bottom: "10%", width: 6 } },
          { edge: "nw", cursor: "nwse-resize", style: { top: -4, left: -4, width: 8, height: 8 } },
          { edge: "ne", cursor: "nesw-resize", style: { top: -4, right: -4, width: 8, height: 8 } },
          { edge: "sw", cursor: "nesw-resize", style: { bottom: -4, left: -4, width: 8, height: 8 } },
          { edge: "se", cursor: "nwse-resize", style: { bottom: -4, right: -4, width: 8, height: 8 } },
        ];

        return (
          <>
            {/* Dataset extent (non-editable, amber) */}
            {datasetExtentOverlay && (() => {
              const de = datasetExtentOverlay.extent;
              const [dx1, dy1] = vp.project([de.west, de.north]);
              const [dx2, dy2] = vp.project([de.east, de.south]);
              const dl = Math.min(dx1, dx2);
              const dt = Math.min(dy1, dy2);
              const dw = Math.abs(dx2 - dx1);
              const dh = Math.abs(dy2 - dy1);
              return (
                <div
                  className="absolute pointer-events-none z-20"
                  style={{ left: dl, top: dt, width: dw, height: dh }}
                >
                  <div className="w-full h-full border-2 border-amber-400 border-dashed bg-amber-400/8 rounded-sm" />
                  <button
                    className="absolute -top-6 left-0 pointer-events-auto text-[9px] bg-card/90 backdrop-blur-sm text-content-secondary hover:text-foreground px-1.5 py-0.5 rounded shadow-sm flex items-center gap-1"
                    onClick={() => setDatasetExtentOverlay(null)}
                  >
                    <span className="inline-block w-1.5 h-1.5 rounded-full bg-amber-400" />
                    Hide extent
                  </button>
                </div>
              );
            })()}

            {/* Filter extent (editable, indigo) */}
            {spatialExtent && spatialExtentVisible && (() => {
              const [x1, y1] = vp.project([spatialExtent.west, spatialExtent.north]);
              const [x2, y2] = vp.project([spatialExtent.east, spatialExtent.south]);
              const fl = Math.min(x1, x2);
              const ft = Math.min(y1, y2);
              const fw = Math.abs(x2 - x1);
              const fh = Math.abs(y2 - y1);

              const handleMove = (e: React.PointerEvent) => {
                e.preventDefault();
                e.stopPropagation();
                const el = e.currentTarget as HTMLElement;
                el.setPointerCapture(e.pointerId);
                const startExtent = { ...spatialExtent! };
                const startMx = e.clientX;
                const startMy = e.clientY;

                const onMove = (ev: PointerEvent) => {
                  const dx = ev.clientX - startMx;
                  const dy = ev.clientY - startMy;
                  const [startLon, startLat] = vp.unproject([fl + fw / 2, ft + fh / 2]);
                  const [newLon, newLat] = vp.unproject([fl + fw / 2 + dx, ft + fh / 2 + dy]);
                  const dLon = newLon - startLon;
                  const dLat = newLat - startLat;
                  setSpatialExtent({
                    west: startExtent.west + dLon,
                    east: startExtent.east + dLon,
                    north: startExtent.north + dLat,
                    south: startExtent.south + dLat,
                  });
                };

                const onUp = () => {
                  el.releasePointerCapture(e.pointerId);
                  window.removeEventListener("pointermove", onMove);
                  window.removeEventListener("pointerup", onUp);
                };
                window.addEventListener("pointermove", onMove);
                window.addEventListener("pointerup", onUp);
              };

              return (
                <div
                  className="absolute pointer-events-none z-20"
                  style={{ left: fl, top: ft, width: fw, height: fh }}
                >
                  <div
                    className="w-full h-full border-2 border-indigo-400 bg-indigo-400/10 rounded-sm pointer-events-auto cursor-grab active:cursor-grabbing"
                    onPointerDown={handleMove}
                  />
                  {handles.map((hndl) => (
                    <div
                      key={hndl.edge}
                      className="absolute pointer-events-auto bg-indigo-400 rounded-full opacity-0 hover:opacity-100 transition-opacity"
                      style={{ ...hndl.style, cursor: hndl.cursor, position: "absolute" }}
                      onPointerDown={handleDrag(hndl.edge)}
                    />
                  ))}
                  <button
                    className="absolute -top-6 right-0 pointer-events-auto text-[9px] bg-card/90 backdrop-blur-sm text-content-secondary hover:text-foreground px-1.5 py-0.5 rounded shadow-sm flex items-center gap-1"
                    onClick={() => setSpatialExtent(null)}
                  >
                    <span className="inline-block w-1.5 h-1.5 rounded-full bg-indigo-400" />
                    Hide filter
                  </button>
                </div>
              );
            })()}

            {(datasetExtentOverlay || (spatialExtent && spatialExtentVisible)) && (
              <div className="absolute top-2 right-2 z-20 bg-card/90 backdrop-blur-sm rounded-[3px] px-2 py-1.5 space-y-1 shadow-sm">
                {datasetExtentOverlay && (
                  <div className="flex items-center gap-1.5 text-[9px] text-content-secondary">
                    <span className="inline-block w-2 h-2 rounded-full bg-amber-400" />
                    Dataset extent
                  </div>
                )}
                {spatialExtent && spatialExtentVisible && (
                  <div className="flex items-center gap-1.5 text-[9px] text-content-secondary">
                    <span className="inline-block w-2 h-2 rounded-full bg-indigo-400" />
                    Filter extent
                  </div>
                )}
              </div>
            )}
          </>
        );
      })()}

      <MapLegend layers={legendLayers} />

      <div className="absolute bottom-2 left-2 z-10 bg-card/80 backdrop-blur-sm rounded-[3px] px-2 py-1 text-[10px] text-content-secondary font-mono">
        {viewState.latitude.toFixed(4)}, {viewState.longitude.toFixed(4)} | z
        {viewState.zoom.toFixed(1)}
        {activeDatasetIds.length > 0 && ` | ${activeDatasetIds.length} ds`}
        {mapLayers.some((l) => l.style !== "points") &&
          ` | styles: ${JSON.stringify(Object.fromEntries(mapLayers.map((l) => [l.datasetId, l.style])))}`}
      </div>
    </div>
  );
}

"use client";

/**
 * Feed `map-runtime-store` from a mounted map: its size, live camera
 * and visible bounds, and per layer what it loaded. The agent reads these
 * through `map-state-snapshot.ts`.
 */

import { useCallback, useEffect, useRef } from "react";
import type { MutableRefObject } from "react";
import { WebMercatorViewport } from "@deck.gl/core";
import type { MapViewState } from "@deck.gl/core";
import {
  useMapRuntimeStore,
  type MapLayerRuntime,
} from "@/lib/map/map-runtime-store";

/** The camera settles this long after the last view change before it is read. */
const VIEW_REPORT_DEBOUNCE_MS = 200;

/** `[minLon, minLat, maxLon, maxLat]` the map shows at `view` and this size. */
export function visibleBounds(
  view: Pick<MapViewState, "longitude" | "latitude" | "zoom" | "pitch" | "bearing">,
  width: number,
  height: number,
): [number, number, number, number] | null {
  if (!(width > 0 && height > 0)) return null;
  try {
    const [minLon, minLat, maxLon, maxLat] = new WebMercatorViewport({
      ...view,
      width,
      height,
    }).getBounds();
    return [minLon, minLat, maxLon, maxLat];
  } catch {
    return null;
  }
}

/**
 * Register a mounted map and report its view after each change settles.
 *
 * @returns `report()` — call on every view-state change; it is debounced.
 */
export function useReportMapView(
  viewportId: string,
  viewStateRef: MutableRefObject<MapViewState>,
  containerRef: MutableRefObject<HTMLDivElement | null>,
): () => void {
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const report = useCallback(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      const view = viewStateRef.current;
      const width = containerRef.current?.clientWidth ?? 0;
      const height = containerRef.current?.clientHeight ?? 0;
      useMapRuntimeStore.getState().setView(viewportId, {
        width,
        height,
        longitude: view.longitude,
        latitude: view.latitude,
        zoom: view.zoom,
        bounds: visibleBounds(view, width, height),
      });
    }, VIEW_REPORT_DEBOUNCE_MS);
  }, [viewportId, viewStateRef, containerRef]);

  useEffect(() => {
    const store = useMapRuntimeStore.getState();
    store.mountMap(viewportId);
    report();
    const el = containerRef.current;
    const observer =
      el && typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => report()) : null;
    if (el && observer) observer.observe(el);
    return () => {
      observer?.disconnect();
      if (timerRef.current) clearTimeout(timerRef.current);
      useMapRuntimeStore.getState().unmountMap(viewportId);
    };
  }, [viewportId, report, containerRef]);

  return report;
}

/** Report one layer's loaded facts while it is on the map. */
export function useReportLayerRuntime(
  viewportId: string,
  datasetId: string,
  facts: MapLayerRuntime,
): void {
  const { featureCount, drawnCount, truncated, loading, color, title } = facts;
  useEffect(() => {
    useMapRuntimeStore.getState().setLayer(viewportId, datasetId, {
      featureCount,
      drawnCount,
      truncated,
      loading,
      color,
      title,
    });
  }, [viewportId, datasetId, featureCount, drawnCount, truncated, loading, color, title]);

  useEffect(
    () => () => useMapRuntimeStore.getState().removeLayer(viewportId, datasetId),
    [viewportId, datasetId],
  );
}

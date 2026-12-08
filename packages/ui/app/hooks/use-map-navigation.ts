"use client";

import { useEffect, useRef } from "react";
import { FlyToInterpolator } from "@deck.gl/core";
import type { MapViewState } from "@deck.gl/core";
import type { MapViewState as MapViewCommand } from "@/lib/store/selection-slice";

/**
 * Leaf hook: drives imperative camera moves for a map viewport.
 *
 *  - Fly-to / fit-to-data commands from chat ui_actions (the `mapView`
 *    one-shot command channel), including deferring a fit until dataset
 *    bounds arrive.
 *  - Auto-fit when a dataset is added to the map: the map frames the new
 *    data as soon as its bounds load, so "show me X" both renders the
 *    points AND zooms to them even when the agent never emits an explicit
 *    `fit_to_data`. An explicit fly-to command always wins over an auto-fit.
 *
 * Encapsulates the map manipulation that genuinely requires useEffect.
 */
export function useMapNavigation({
  mapView,
  clearMapView,
  fitToBounds,
  pendingFitRef,
  setViewState,
  datasetBounds,
  activeDatasetIds = [],
}: {
  mapView: Omit<MapViewCommand, "viewportId"> | null;
  clearMapView: () => void;
  fitToBounds: (bounds?: [[number, number], [number, number]]) => boolean;
  pendingFitRef: React.MutableRefObject<boolean>;
  setViewState: React.Dispatch<React.SetStateAction<MapViewState>>;
  datasetBounds: Record<string, [[number, number], [number, number]] | null>;
  /**
   * Dataset ids currently rendered on this map. A newly appearing id triggers
   * an auto-fit; the set present at mount is treated as the baseline so a
   * restored workspace's persisted camera is not overridden.
   */
  activeDatasetIds?: string[];
}) {
  useEffect(() => {
    // Case 1: mapView set by chat — explicit bounds, fly-to, or fit sentinel
    if (mapView) {
      if (mapView.bounds) {
        // Explicit agent-supplied extent: frame exactly this box. It does not
        // depend on datasetBounds, so it applies immediately rather than
        // deferring.
        fitToBounds(mapView.bounds);
        pendingFitRef.current = false;
      } else if (mapView.longitude === 0 && mapView.latitude === 0 && mapView.zoom === 0) {
        // fit_to_data sentinel
        if (!fitToBounds()) {
          // Bounds not ready yet — defer until they arrive
          pendingFitRef.current = true;
        }
      } else if (mapView.longitude !== 0 || mapView.latitude !== 0) {
        setViewState((prev) => ({
          ...prev,
          longitude: mapView.longitude,
          latitude: mapView.latitude,
          zoom: mapView.zoom,
          transitionDuration: mapView.transitionDuration ?? 1500,
          // A controlled viewState needs an explicit interpolator for the
          // transition to run (and repaint) without a user interaction —
          // transitionDuration alone leaves deck.gl waiting for a pointer
          // event before it flies. See deck.gl controllers/transition-manager.
          transitionInterpolator: new FlyToInterpolator({ speed: 1.2 }),
        }));
        // An explicit fly-to is deliberate navigation, so it wins over any
        // pending auto-fit — otherwise data finishing loading a moment later
        // would yank the camera away from where the agent just pointed it.
        pendingFitRef.current = false;
      }
      clearMapView();
      return;
    }
    // Case 2: bounds updated while a fit-to-data is pending (explicit fit or
    // the auto-fit below both defer through this same flag)
    if (pendingFitRef.current) {
      fitToBounds();
    }
  }, [mapView, datasetBounds, clearMapView, fitToBounds, pendingFitRef, setViewState]);

  // Auto-fit newly added datasets. Mirrors the fit_to_data sentinel: fit now if
  // bounds are ready, otherwise defer via pendingFitRef until they load (Case 2
  // above completes it). Skipped while an explicit command is being processed
  // this run so chat navigation is never overridden.
  const knownDatasetIdsRef = useRef<Set<string> | null>(null);
  useEffect(() => {
    if (knownDatasetIdsRef.current === null) {
      // Baseline: datasets already present at mount (e.g. a restored workspace)
      // must not auto-fit over the persisted camera.
      knownDatasetIdsRef.current = new Set(activeDatasetIds);
      return;
    }
    const known = knownDatasetIdsRef.current;
    const hasNewDataset = activeDatasetIds.some((id) => !known.has(id));
    knownDatasetIdsRef.current = new Set(activeDatasetIds);
    if (!hasNewDataset || mapView) return;
    if (!fitToBounds()) {
      pendingFitRef.current = true;
    }
  }, [activeDatasetIds, mapView, fitToBounds, pendingFitRef]);
}

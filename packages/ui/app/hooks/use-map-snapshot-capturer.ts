"use client";

import { useEffect, useRef } from "react";
import type { MutableRefObject } from "react";
import type { DeckGLRef } from "@deck.gl/react";
import type { MapRef } from "react-map-gl/maplibre";
import { registerMapCapturer, SNAPSHOT_CAMERA_IDLE_MS } from "@/lib/map/map-snapshot";

export interface MapSettleInputs {
  /** The camera; any change restarts the idle window. */
  viewState: unknown;
  /** Layers this map should show. */
  expectedLayers: number;
  /** Layers whose data has loaded. */
  readyLayers: number;
  /** Layers deck.gl has drawn. */
  renderedLayers: number;
  /** True while a fit_to_data waits for bounds. */
  pendingFitRef: MutableRefObject<boolean>;
}

/**
 * Register a map viewport for the agent's `ui.snapshot()`.
 *
 * Returns the refs to put on `<DeckGL>` and `<Map>`. The registered capturer
 * hands out the basemap canvas then the deck.gl canvas, and reports the map
 * settled only once every layer has loaded and drawn, MapLibre has its tiles,
 * no fit is pending, and the camera has been still for a moment, so a capture
 * shows the result of the actions before it rather than a frame mid-flight.
 */
export function useMapSnapshotCapturer(
  viewportId: string,
  inputs: MapSettleInputs,
): {
  deckRef: MutableRefObject<DeckGLRef | null>;
  mapRef: MutableRefObject<MapRef | null>;
} {
  const deckRef = useRef<DeckGLRef | null>(null);
  const mapRef = useRef<MapRef | null>(null);
  const lastCameraMoveRef = useRef(0);
  const countsRef = useRef({ expected: 0, ready: 0, rendered: 0 });
  const { viewState, expectedLayers, readyLayers, renderedLayers, pendingFitRef } = inputs;

  useEffect(() => {
    lastCameraMoveRef.current = Date.now();
  }, [viewState]);

  useEffect(() => {
    countsRef.current = {
      expected: expectedLayers,
      ready: readyLayers,
      rendered: renderedLayers,
    };
  }, [expectedLayers, readyLayers, renderedLayers]);

  useEffect(
    () =>
      registerMapCapturer(viewportId, {
        canvases: () => {
          const canvases: HTMLCanvasElement[] = [];
          const basemap = mapRef.current?.getMap().getCanvas();
          if (basemap) canvases.push(basemap);
          const data = deckRef.current?.deck?.getCanvas();
          if (data) canvases.push(data);
          return canvases;
        },
        isSettled: () => {
          const counts = countsRef.current;
          const map = mapRef.current?.getMap();
          return (
            counts.ready === counts.expected &&
            counts.rendered === counts.ready &&
            !pendingFitRef.current &&
            (map ? map.loaded() : true) &&
            Date.now() - lastCameraMoveRef.current >= SNAPSHOT_CAMERA_IDLE_MS
          );
        },
      }),
    [viewportId, pendingFitRef],
  );

  return { deckRef, mapRef };
}

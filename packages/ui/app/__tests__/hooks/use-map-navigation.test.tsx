/**
 * Contract under test — hooks/use-map-navigation.ts
 *
 * useMapNavigation({ mapView, clearMapView, fitToBounds, pendingFitRef,
 *                    setViewState, datasetBounds }):
 *
 * On each effect run:
 *   Case 1 — mapView present:
 *     a) Sentinel {longitude:0, latitude:0, zoom:0} means "fit to data":
 *        - calls fitToBounds(); if it returns false (bounds not ready),
 *          sets pendingFitRef.current = true to defer the fit
 *        - if it returns true, the pending flag is NOT set
 *        - setViewState is never called for the sentinel
 *     b) Any other mapView (non-zero lon or lat): merges
 *        {longitude, latitude, zoom, transitionDuration, transitionInterpolator}
 *        into the previous view state via setViewState updater;
 *        transitionDuration defaults to 1500 when unset; a FlyToInterpolator is
 *        attached so the controlled deck.gl transition runs (and repaints)
 *        without a user interaction; other prior fields (e.g. pitch) preserved
 *     c) In both sub-cases clearMapView() is invoked afterward (one-shot
 *        command consumption), and the pending-fit branch is NOT evaluated
 *        in the same run.
 *   Case 2 — mapView null and pendingFitRef.current true:
 *     - a change to datasetBounds re-runs the effect and retries
 *       fitToBounds()
 *   Case 3 — mapView null and no pending fit: does nothing (no fit, no
 *     view-state change, no clear).
 */
import { renderHook } from "@testing-library/react";
import React from "react";
import { FlyToInterpolator } from "@deck.gl/core";
import { useMapNavigation } from "@/hooks/use-map-navigation";
import type { MapViewState } from "@deck.gl/core";

type MapView = {
  longitude: number;
  latitude: number;
  zoom: number;
  transitionDuration?: number;
} | null;

type Bounds = Record<string, [[number, number], [number, number]] | null>;

function setup(initial: { mapView: MapView; datasetBounds?: Bounds }) {
  const clearMapView = jest.fn();
  const fitToBounds = jest.fn().mockReturnValue(true);
  const pendingFitRef = { current: false } as React.MutableRefObject<boolean>;

  // Track view state through the functional updater so we assert the
  // user-visible camera outcome, not call shapes.
  let viewState: MapViewState = {
    longitude: -100,
    latitude: 40,
    zoom: 4,
    pitch: 30,
    bearing: 10,
  };
  const setViewState = jest.fn(
    (updater: React.SetStateAction<MapViewState>) => {
      viewState =
        typeof updater === "function" ? updater(viewState) : updater;
    },
  );

  const rendered = renderHook(
    (props: { mapView: MapView; datasetBounds: Bounds }) =>
      useMapNavigation({
        mapView: props.mapView,
        clearMapView,
        fitToBounds,
        pendingFitRef,
        setViewState,
        datasetBounds: props.datasetBounds,
      }),
    {
      initialProps: {
        mapView: initial.mapView,
        datasetBounds: initial.datasetBounds ?? {},
      },
    },
  );

  return {
    ...rendered,
    clearMapView,
    fitToBounds,
    pendingFitRef,
    setViewState,
    getViewState: () => viewState,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("useMapNavigation — fly-to commands", () => {
  it("applies a fly-to mapView onto the previous view state and consumes the command", () => {
    const s = setup({
      mapView: { longitude: 12.5, latitude: 41.9, zoom: 9 },
    });

    expect(s.getViewState()).toEqual({
      longitude: 12.5,
      latitude: 41.9,
      zoom: 9,
      transitionDuration: 1500, // default applied
      // Explicit interpolator so the controlled viewState transition runs
      // without waiting for a pointer event (the auto-pan fix).
      transitionInterpolator: expect.any(FlyToInterpolator),
      pitch: 30, // prior fields preserved
      bearing: 10,
    });
    expect(s.clearMapView).toHaveBeenCalledTimes(1);
    expect(s.fitToBounds).not.toHaveBeenCalled();
    expect(s.pendingFitRef.current).toBe(false);
  });

  it("honors an explicit transitionDuration", () => {
    const s = setup({
      mapView: { longitude: 1, latitude: 2, zoom: 3, transitionDuration: 250 },
    });

    expect(s.getViewState().transitionDuration).toBe(250);
  });

  it("flies to a location on the equator (latitude 0) as long as longitude is non-zero", () => {
    const s = setup({ mapView: { longitude: 10, latitude: 0, zoom: 5 } });

    expect(s.getViewState().longitude).toBe(10);
    expect(s.getViewState().latitude).toBe(0);
    expect(s.getViewState().zoom).toBe(5);
    expect(s.clearMapView).toHaveBeenCalledTimes(1);
  });

  it("flies to a location on the prime meridian (longitude 0) as long as latitude is non-zero", () => {
    const s = setup({ mapView: { longitude: 0, latitude: 51.5, zoom: 6 } });

    expect(s.getViewState().longitude).toBe(0);
    expect(s.getViewState().latitude).toBe(51.5);
  });
});

describe("useMapNavigation — fit-to-data sentinel", () => {
  const sentinel = { longitude: 0, latitude: 0, zoom: 0 };

  it("fits immediately when bounds are ready and does not defer", () => {
    const s = setup({ mapView: sentinel });
    s.fitToBounds.mockReturnValue(true);

    expect(s.fitToBounds).toHaveBeenCalledTimes(1);
    expect(s.pendingFitRef.current).toBe(false);
    expect(s.setViewState).not.toHaveBeenCalled();
    expect(s.clearMapView).toHaveBeenCalledTimes(1);
  });

  it("defers the fit when bounds are not ready, then retries when bounds arrive", () => {
    const s = setup({ mapView: null });
    s.fitToBounds.mockReturnValueOnce(false);

    // Sentinel arrives before bounds
    s.rerender({ mapView: sentinel, datasetBounds: {} });
    expect(s.pendingFitRef.current).toBe(true);
    expect(s.clearMapView).toHaveBeenCalledTimes(1);
    expect(s.fitToBounds).toHaveBeenCalledTimes(1);

    // mapView was consumed; bounds now arrive → retry via Case 2
    s.fitToBounds.mockReturnValue(true);
    s.rerender({
      mapView: null,
      datasetBounds: { ds1: [[-10, -5], [10, 5]] },
    });
    expect(s.fitToBounds).toHaveBeenCalledTimes(2);
    // clearMapView is not called again for the pending-fit retry
    expect(s.clearMapView).toHaveBeenCalledTimes(1);
    expect(s.setViewState).not.toHaveBeenCalled();
  });

  it("does not retry a fit on bounds updates when no fit is pending", () => {
    const s = setup({ mapView: null });

    s.rerender({
      mapView: null,
      datasetBounds: { ds1: [[-1, -1], [1, 1]] },
    });

    expect(s.fitToBounds).not.toHaveBeenCalled();
    expect(s.setViewState).not.toHaveBeenCalled();
    expect(s.clearMapView).not.toHaveBeenCalled();
  });

  it("skips the pending-fit retry in the same run a mapView is handled", () => {
    const s = setup({ mapView: null });
    s.pendingFitRef.current = true;

    // A fly-to arrives while a fit is pending: only the fly-to path runs
    s.rerender({
      mapView: { longitude: 5, latitude: 6, zoom: 7 },
      datasetBounds: {},
    });

    expect(s.fitToBounds).not.toHaveBeenCalled();
    expect(s.getViewState().longitude).toBe(5);
    expect(s.clearMapView).toHaveBeenCalledTimes(1);
  });
});

describe("useMapNavigation — idle", () => {
  it("does nothing when mapView is null and nothing is pending", () => {
    const s = setup({ mapView: null });

    expect(s.fitToBounds).not.toHaveBeenCalled();
    expect(s.setViewState).not.toHaveBeenCalled();
    expect(s.clearMapView).not.toHaveBeenCalled();
    expect(s.getViewState()).toEqual({
      longitude: -100,
      latitude: 40,
      zoom: 4,
      pitch: 30,
      bearing: 10,
    });
  });
});

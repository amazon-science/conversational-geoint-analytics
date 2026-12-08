/**
 * Contract for hooks/use-map-navigation.ts (derived from its signature and
 * documented behavior):
 *
 * When `mapView` is non-null the hook consumes it exactly once (always calls
 * clearMapView afterwards), with two behaviors:
 *   1. Sentinel (longitude=0, latitude=0, zoom=0) means "fit to data":
 *      - Calls fitToBounds(). If it returns false (bounds not ready), sets
 *        pendingFitRef.current = true so the fit is deferred.
 *      - If fitToBounds() returns true, no pending flag is set.
 *   2. Otherwise (any non-zero lon/lat) it is a fly-to command:
 *      - Calls setViewState with an updater that merges longitude, latitude,
 *        zoom onto the previous view state, applies transitionDuration
 *        (defaulting to 1500 when not provided), and attaches a
 *        FlyToInterpolator. A controlled deck.gl viewState needs an explicit
 *        interpolator for the transition to run (and repaint) without a user
 *        interaction — transitionDuration alone leaves the map idle until a
 *        pointer event, which is the "have to click to pan" bug this guards.
 *      - Does NOT touch pendingFitRef or call fitToBounds.
 *
 * When `mapView` is null:
 *   - If pendingFitRef.current is true, re-attempts fitToBounds() whenever
 *     datasetBounds changes (deferred fit-to-data).
 *   - If no fit is pending, does nothing (no fitToBounds, no setViewState,
 *     no clearMapView).
 */
import { renderHook } from "@testing-library/react";
import { FlyToInterpolator } from "@deck.gl/core";
import type { MapViewState } from "@deck.gl/core";
import { useMapNavigation } from "@/hooks/use-map-navigation";

type Props = Parameters<typeof useMapNavigation>[0];

function makeProps(overrides: Partial<Props> = {}): Props {
  return {
    mapView: null,
    clearMapView: jest.fn(),
    fitToBounds: jest.fn().mockReturnValue(true),
    pendingFitRef: { current: false },
    setViewState: jest.fn(),
    datasetBounds: {},
    ...overrides,
  };
}

/** Apply the functional updater passed to setViewState to a base state. */
function applyUpdater(
  setViewState: jest.Mock,
  prev: MapViewState,
): MapViewState {
  const updater = setViewState.mock.calls[0][0];
  return typeof updater === "function" ? updater(prev) : updater;
}

describe("useMapNavigation", () => {
  it("flies to a chat-provided view, merging onto previous state", () => {
    const props = makeProps({
      mapView: { longitude: 10, latitude: 20, zoom: 5 },
    });
    renderHook(() => useMapNavigation(props));

    const setViewState = props.setViewState as jest.Mock;
    expect(setViewState).toHaveBeenCalledTimes(1);
    const prev: MapViewState = {
      longitude: -100,
      latitude: 40,
      zoom: 2,
      pitch: 30,
    };
    const next = applyUpdater(setViewState, prev);
    expect(next).toEqual({
      longitude: 10,
      latitude: 20,
      zoom: 5,
      pitch: 30,
      transitionDuration: 1500,
      // Explicit interpolator so the controlled viewState transition actually
      // runs without waiting for a pointer event (the auto-pan fix).
      transitionInterpolator: expect.any(FlyToInterpolator),
    });
    // Command is consumed
    expect(props.clearMapView).toHaveBeenCalledTimes(1);
    // Fly-to must not trigger fit-to-data machinery
    expect(props.fitToBounds).not.toHaveBeenCalled();
    expect(props.pendingFitRef.current).toBe(false);
  });

  it("honors an explicit transitionDuration", () => {
    const props = makeProps({
      mapView: { longitude: 1, latitude: 2, zoom: 3, transitionDuration: 250 },
    });
    renderHook(() => useMapNavigation(props));

    const next = applyUpdater(props.setViewState as jest.Mock, {
      longitude: 0,
      latitude: 0,
      zoom: 0,
    });
    expect(next.transitionDuration).toBe(250);
  });

  it("frames an explicit bounds command immediately via fitToBounds(bounds)", () => {
    // A fit_to_bounds command carries an explicit box on the sentinel. The
    // hook passes it straight to fitToBounds — it does not depend on
    // datasetBounds
    const fitToBounds = jest.fn().mockReturnValue(true);
    const bounds: [[number, number], [number, number]] = [
      [-5, -4],
      [6, 7],
    ];
    const props = makeProps({
      mapView: { longitude: 0, latitude: 0, zoom: 0, bounds },
      fitToBounds,
    });
    renderHook(() => useMapNavigation(props));

    expect(fitToBounds).toHaveBeenCalledTimes(1);
    expect(fitToBounds).toHaveBeenCalledWith(bounds);
    // Explicit navigation — no pending defer, no fly-to setViewState here.
    expect(props.pendingFitRef.current).toBe(false);
    expect(props.setViewState).not.toHaveBeenCalled();
    expect(props.clearMapView).toHaveBeenCalledTimes(1);
  });

  it("an explicit bounds command cancels a pending auto-fit", () => {
    const pendingFitRef = { current: true };
    const props = makeProps({
      mapView: {
        longitude: 0,
        latitude: 0,
        zoom: 0,
        bounds: [
          [0, 0],
          [1, 1],
        ],
      },
      pendingFitRef,
      fitToBounds: jest.fn().mockReturnValue(true),
    });
    renderHook(() => useMapNavigation(props));

    expect(pendingFitRef.current).toBe(false);
    expect(props.clearMapView).toHaveBeenCalledTimes(1);
  });

  it("treats (0,0,0) as fit-to-data and fits immediately when bounds are ready", () => {
    const fitToBounds = jest.fn().mockReturnValue(true);
    const props = makeProps({
      mapView: { longitude: 0, latitude: 0, zoom: 0 },
      fitToBounds,
    });
    renderHook(() => useMapNavigation(props));

    expect(fitToBounds).toHaveBeenCalledTimes(1);
    expect(props.pendingFitRef.current).toBe(false);
    expect(props.setViewState).not.toHaveBeenCalled();
    expect(props.clearMapView).toHaveBeenCalledTimes(1);
  });

  it("defers fit-to-data when bounds are not ready, then fits when bounds arrive", () => {
    const fitToBounds = jest.fn().mockReturnValue(false);
    const clearMapView = jest.fn();
    const pendingFitRef = { current: false };

    const initial = makeProps({
      mapView: { longitude: 0, latitude: 0, zoom: 0 },
      fitToBounds,
      clearMapView,
      pendingFitRef,
    });

    const { rerender } = renderHook((p: Props) => useMapNavigation(p), {
      initialProps: initial,
    });

    // Bounds weren't ready — the fit is marked pending and command consumed
    expect(fitToBounds).toHaveBeenCalledTimes(1);
    expect(pendingFitRef.current).toBe(true);
    expect(clearMapView).toHaveBeenCalledTimes(1);

    // Bounds arrive later (mapView already cleared)
    fitToBounds.mockReturnValue(true);
    rerender(
      makeProps({
        mapView: null,
        fitToBounds,
        clearMapView,
        pendingFitRef,
        datasetBounds: {
          "ds-1": [
            [-10, -10],
            [10, 10],
          ],
        },
      }),
    );

    expect(fitToBounds).toHaveBeenCalledTimes(2);
  });

  it("does nothing when mapView is null and no fit is pending", () => {
    const props = makeProps({
      mapView: null,
      pendingFitRef: { current: false },
      datasetBounds: {
        "ds-1": [
          [0, 0],
          [1, 1],
        ],
      },
    });
    renderHook(() => useMapNavigation(props));

    expect(props.fitToBounds).not.toHaveBeenCalled();
    expect(props.setViewState).not.toHaveBeenCalled();
    expect(props.clearMapView).not.toHaveBeenCalled();
  });

  it("does not fit or fly for a (0,0) view with non-zero zoom, but still consumes it", () => {
    // (0,0,zoom!=0) is neither the fit-to-data sentinel (zoom must be 0)
    // nor a fly-to (lon/lat both zero) — it is consumed without navigation.
    const props = makeProps({
      mapView: { longitude: 0, latitude: 0, zoom: 5 },
    });
    renderHook(() => useMapNavigation(props));

    expect(props.fitToBounds).not.toHaveBeenCalled();
    expect(props.setViewState).not.toHaveBeenCalled();
    expect(props.pendingFitRef.current).toBe(false);
    expect(props.clearMapView).toHaveBeenCalledTimes(1);
  });

  it("consumes a mapView even when only one coordinate is non-zero", () => {
    // longitude 0 but latitude non-zero is still a fly-to, not the sentinel
    const props = makeProps({
      mapView: { longitude: 0, latitude: 45, zoom: 4 },
    });
    renderHook(() => useMapNavigation(props));

    const next = applyUpdater(props.setViewState as jest.Mock, {
      longitude: 5,
      latitude: 5,
      zoom: 1,
    });
    expect(next.latitude).toBe(45);
    expect(next.longitude).toBe(0);
    expect(next.zoom).toBe(4);
    expect(props.fitToBounds).not.toHaveBeenCalled();
    expect(props.clearMapView).toHaveBeenCalledTimes(1);
  });

  describe("auto-fit on dataset add", () => {
    it("fits when a dataset is added after mount and bounds are ready", () => {
      const fitToBounds = jest.fn().mockReturnValue(true);
      const pendingFitRef = { current: false };
      const base = { fitToBounds, pendingFitRef };

      const { rerender } = renderHook((p: Props) => useMapNavigation(p), {
        initialProps: makeProps({ ...base, activeDatasetIds: [] }),
      });
      // Mount is the baseline — no fit yet.
      expect(fitToBounds).not.toHaveBeenCalled();

      rerender(makeProps({ ...base, activeDatasetIds: ["ds-1"] }));

      expect(fitToBounds).toHaveBeenCalledTimes(1);
      expect(pendingFitRef.current).toBe(false);
    });

    it("defers the fit until bounds arrive when a dataset is added", () => {
      const fitToBounds = jest.fn().mockReturnValue(false);
      const pendingFitRef = { current: false };
      const base = { fitToBounds, pendingFitRef };

      const { rerender } = renderHook((p: Props) => useMapNavigation(p), {
        initialProps: makeProps({ ...base, activeDatasetIds: [] }),
      });

      rerender(makeProps({ ...base, activeDatasetIds: ["ds-1"] }));
      // Bounds not ready — fit is marked pending so Case 2 completes it later.
      expect(fitToBounds).toHaveBeenCalledTimes(1);
      expect(pendingFitRef.current).toBe(true);

      // Bounds arrive → the shared deferred-fit path (Case 2) fits. The real
      // fitToBounds clears pendingFitRef on success; the mock only records.
      fitToBounds.mockReturnValue(true);
      rerender(
        makeProps({
          ...base,
          activeDatasetIds: ["ds-1"],
          datasetBounds: { "ds-1": [[-10, -10], [10, 10]] },
        }),
      );
      expect(fitToBounds).toHaveBeenCalledTimes(2);
    });

    it("does not auto-fit datasets already present at mount", () => {
      // A restored workspace's persisted camera must survive; pre-existing
      // datasets are the baseline, not a new addition.
      const props = makeProps({ activeDatasetIds: ["ds-1", "ds-2"] });
      renderHook(() => useMapNavigation(props));

      expect(props.fitToBounds).not.toHaveBeenCalled();
    });

    it("does not auto-fit a newly added dataset while an explicit command is in flight", () => {
      // Guard: a dataset appearing in the same render as a fly-to must NOT
      // trigger the auto-fit path — the explicit navigation owns the camera.
      const fitToBounds = jest.fn().mockReturnValue(true);
      const setViewState = jest.fn();
      const clearMapView = jest.fn();
      const pendingFitRef = { current: false };
      const base = { fitToBounds, setViewState, clearMapView, pendingFitRef };

      const { rerender } = renderHook((p: Props) => useMapNavigation(p), {
        initialProps: makeProps({ ...base, mapView: null, activeDatasetIds: [] }),
      });

      // New dataset AND a fly-to arrive together.
      rerender(
        makeProps({
          ...base,
          mapView: { longitude: 10, latitude: 20, zoom: 5 },
          activeDatasetIds: ["ds-1"],
        }),
      );

      // Only the Case-1 fly-to ran; the auto-fit path was suppressed.
      expect(setViewState).toHaveBeenCalledTimes(1);
      expect(fitToBounds).not.toHaveBeenCalled();
    });

    it("lets an explicit fly-to win by cancelling a pending auto-fit", () => {
      const pendingFitRef = { current: true };
      const props = makeProps({
        mapView: { longitude: 10, latitude: 20, zoom: 5 },
        pendingFitRef,
        fitToBounds: jest.fn().mockReturnValue(true),
      });
      renderHook(() => useMapNavigation(props));

      // The fly-to applied and reset the deferred/auto fit so loading data
      // can't drag the camera off the requested location.
      expect(props.setViewState).toHaveBeenCalledTimes(1);
      expect(pendingFitRef.current).toBe(false);
    });
  });
});

/**
 * Contract for hooks/use-persist-camera.ts (usePersistCamera), #492:
 *
 * - usePersistCamera(viewportId, viewStateRef, setMapCamera) persists a map
 *   viewport's camera into its own per-map state.
 * - It returns a debounced `persistNow(camera)` function: callers invoke it
 *   on every view-state change and the camera is written once, ~500ms after
 *   interaction stops — so persistence happens DURING use, not only unmount.
 * - Mounting/re-rendering alone must NOT write anything.
 * - On unmount it flushes the LATEST value from viewStateRef.current exactly
 *   once (covers viewport close before the debounce fires).
 * - longitude/latitude follow the project-wide [lon, lat] (X, Y) convention;
 *   the persisted object must not swap them. pitch/bearing pass through.
 */

import { renderHook, act } from "@testing-library/react";
import type { MutableRefObject } from "react";

import { usePersistCamera } from "@/hooks/use-persist-camera";
import type { MapCameraV1 } from "@/lib/types/viewport-types";

function makeRef(initial: MapCameraV1): MutableRefObject<MapCameraV1> {
  return { current: initial };
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe("usePersistCamera", () => {
  it("does not persist anything on mount or re-render", () => {
    const setMapCamera = jest.fn();
    const ref = makeRef({ longitude: -122.4, latitude: 37.8, zoom: 10 });

    const { rerender } = renderHook(() =>
      usePersistCamera("viewport-1", ref, setMapCamera),
    );

    ref.current = { longitude: 0, latitude: 0, zoom: 1 };
    rerender();
    act(() => jest.runAllTimers());

    expect(setMapCamera).not.toHaveBeenCalled();
  });

  it("persists during interaction after the debounce elapses", () => {
    const setMapCamera = jest.fn();
    const ref = makeRef({ longitude: 0, latitude: 0, zoom: 1 });

    const { result } = renderHook(() =>
      usePersistCamera("viewport-1", ref, setMapCamera),
    );

    act(() => {
      result.current({ longitude: 1, latitude: 2, zoom: 3 });
      result.current({ longitude: 4, latitude: 5, zoom: 6 });
    });
    expect(setMapCamera).not.toHaveBeenCalled();

    act(() => jest.advanceTimersByTime(600));

    // Debounced: only the LAST camera of the interaction burst is written
    expect(setMapCamera.mock.calls).toEqual([
      [
        "viewport-1",
        { longitude: 4, latitude: 5, zoom: 6, pitch: undefined, bearing: undefined },
      ],
    ]);
  });

  it("passes pitch and bearing through", () => {
    const setMapCamera = jest.fn();
    const ref = makeRef({ longitude: 0, latitude: 0, zoom: 1 });

    const { result } = renderHook(() =>
      usePersistCamera("v", ref, setMapCamera),
    );
    act(() => {
      result.current({ longitude: 1, latitude: 2, zoom: 3, pitch: 45, bearing: 90 });
      jest.advanceTimersByTime(600);
    });

    expect(setMapCamera).toHaveBeenCalledWith("v", {
      longitude: 1,
      latitude: 2,
      zoom: 3,
      pitch: 45,
      bearing: 90,
    });
  });

  it("flushes the latest camera from the ref exactly once on unmount", () => {
    const setMapCamera = jest.fn();
    const ref = makeRef({ longitude: -122.4, latitude: 37.8, zoom: 10 });

    const { unmount } = renderHook(() =>
      usePersistCamera("viewport-1", ref, setMapCamera),
    );

    // Camera moved after mount — cleanup must read the ref at unmount time.
    ref.current = { longitude: 12.5, latitude: 41.9, zoom: 6 };

    unmount();

    expect(setMapCamera.mock.calls).toEqual([
      [
        "viewport-1",
        {
          longitude: 12.5,
          latitude: 41.9,
          zoom: 6,
          pitch: undefined,
          bearing: undefined,
        },
      ],
    ]);
  });

  it("persists under the viewport id it was given", () => {
    const setMapCamera = jest.fn();
    const ref = makeRef({ longitude: 1, latitude: 2, zoom: 3 });

    const { unmount } = renderHook(() =>
      usePersistCamera("outline-map", ref, setMapCamera),
    );
    unmount();

    expect(setMapCamera).toHaveBeenCalledTimes(1);
    expect(setMapCamera.mock.calls[0][0]).toBe("outline-map");
  });

  it("does not leak extra runtime fields from the ref into the camera", () => {
    const setMapCamera = jest.fn();
    const ref = makeRef({
      longitude: 5,
      latitude: 6,
      zoom: 7,
      // extra runtime-only field that must not be persisted
      transitionDuration: 1500,
    } as MapCameraV1);

    const { unmount } = renderHook(() =>
      usePersistCamera("v", ref, setMapCamera),
    );
    unmount();

    expect(setMapCamera.mock.calls[0][1]).toEqual({
      longitude: 5,
      latitude: 6,
      zoom: 7,
      pitch: undefined,
      bearing: undefined,
    });
  });
});

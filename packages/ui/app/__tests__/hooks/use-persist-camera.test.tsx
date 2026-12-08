/**
 * Contract for usePersistCamera(viewportId, viewStateRef, setMapCamera), #492:
 *
 * - During render and re-renders with stable inputs (same viewportId /
 *   viewStateRef / setMapCamera identities), it does NOT call setMapCamera
 *   spontaneously.
 * - The returned persistNow(camera) is stable across re-renders with the
 *   same inputs (safe to hand to event handlers) and debounces writes.
 * - On unmount (effect cleanup), it calls setMapCamera exactly once with the
 *   given viewportId and the camera read from viewStateRef.current AT
 *   UNMOUNT TIME (i.e. the latest camera, not the camera at mount time).
 */
import { renderHook, act } from "@testing-library/react";
import type { MutableRefObject } from "react";
import { usePersistCamera } from "@/hooks/use-persist-camera";
import type { MapCameraV1 } from "@/lib/types/viewport-types";

describe("usePersistCamera", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it("persists nothing while mounted or across re-renders with stable inputs", () => {
    const calls: Array<[string, MapCameraV1]> = [];
    const setMapCamera = (id: string, camera: MapCameraV1) => {
      calls.push([id, camera]);
    };
    const viewStateRef: MutableRefObject<MapCameraV1> = {
      current: { longitude: -122.4, latitude: 37.8, zoom: 10 },
    };
    const { rerender } = renderHook(() =>
      usePersistCamera("vp-1", viewStateRef, setMapCamera),
    );

    rerender();
    rerender();
    act(() => jest.runAllTimers());
    expect(calls).toEqual([]);
  });

  it("returns a stable persistNow across re-renders with stable inputs", () => {
    const setMapCamera = jest.fn();
    const viewStateRef: MutableRefObject<MapCameraV1> = {
      current: { longitude: 0, latitude: 0, zoom: 2 },
    };
    const { result, rerender } = renderHook(() =>
      usePersistCamera("vp-1", viewStateRef, setMapCamera),
    );
    const first = result.current;
    rerender();
    expect(result.current).toBe(first);
  });

  it("persists the latest camera state on unmount", () => {
    const calls: Array<[string, MapCameraV1]> = [];
    const viewStateRef: MutableRefObject<MapCameraV1> = {
      current: { longitude: -122.4, latitude: 37.8, zoom: 10 },
    };
    const { unmount } = renderHook(() =>
      usePersistCamera("viewport-42", viewStateRef, (id, camera) => {
        calls.push([id, camera]);
      }),
    );

    // Camera moves after mount — the ref is mutated in place, as map
    // components do. Unmount must persist THIS value, not the mount value.
    viewStateRef.current = { longitude: 12.5, latitude: 41.9, zoom: 6.25 };

    unmount();

    expect(calls).toHaveLength(1);
    expect(calls[0][0]).toBe("viewport-42");
    expect(calls[0][1]).toMatchObject({
      longitude: 12.5,
      latitude: 41.9,
      zoom: 6.25,
    });
  });
});

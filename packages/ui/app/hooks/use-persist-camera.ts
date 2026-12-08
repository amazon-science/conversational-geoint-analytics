"use client";

import { useEffect, useMemo } from "react";
import type { MutableRefObject } from "react";
import type { MapCameraV1 } from "@/lib/types/viewport-types";
import { debounce } from "@/lib/utils/async-utils";

/** Debounce for camera persistence during interaction. */
const CAMERA_PERSIST_DEBOUNCE_MS = 500;

/**
 * Persist a map viewport's camera into its own per-map state.
 *
 * - `persistNow(camera)` is debounced: call it from every view-state change
 *   and the camera is written ~500ms after the user stops panning/zooming,
 *   so a hard refresh mid-session restores the latest position.
 * - Unmount flushes the latest camera from `viewStateRef` once, covering
 *   viewport close/type-switch before the debounce fires.
 */
export function usePersistCamera(
  viewportId: string,
  viewStateRef: MutableRefObject<MapCameraV1>,
  setMapCamera: (id: string, camera: MapCameraV1) => void,
): (camera: MapCameraV1) => void {
  const persistNow = useMemo(
    () =>
      debounce((camera: MapCameraV1) => {
        const { longitude, latitude, zoom, pitch, bearing } = camera;
        setMapCamera(viewportId, { longitude, latitude, zoom, pitch, bearing });
      }, CAMERA_PERSIST_DEBOUNCE_MS),
    [viewportId, setMapCamera],
  );

  useEffect(() => {
    return () => {
      // Intentionally read the ref at cleanup time: the whole point is to
      // flush the *latest* camera when the viewport unmounts.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      const { longitude, latitude, zoom, pitch, bearing } = viewStateRef.current;
      setMapCamera(viewportId, { longitude, latitude, zoom, pitch, bearing });
    };
  }, [viewportId, viewStateRef, setMapCamera]);

  return persistNow;
}

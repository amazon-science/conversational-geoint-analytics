/**
 * A map viewport registers for the agent's `ui.snapshot()`: basemap
 * canvas first, deck.gl canvas over it, and "settled" only once layers, tiles,
 * a pending fit and the camera are all done.
 */

import { renderHook } from '@testing-library/react';

const registered: Array<{ id: string; capturer: any; unregister: jest.Mock }> = [];
jest.mock('@/lib/map/map-snapshot', () => ({
  SNAPSHOT_CAMERA_IDLE_MS: 400,
  registerMapCapturer: (id: string, capturer: unknown) => {
    const unregister = jest.fn();
    registered.push({ id, capturer, unregister });
    return unregister;
  },
}));

import { useMapSnapshotCapturer, type MapSettleInputs } from '@/hooks/use-map-snapshot-capturer';

function inputs(over: Partial<MapSettleInputs> = {}): MapSettleInputs {
  return {
    viewState: { longitude: 0, latitude: 0, zoom: 2 },
    expectedLayers: 1,
    readyLayers: 1,
    renderedLayers: 1,
    pendingFitRef: { current: false },
    ...over,
  };
}

function attach(
  result: ReturnType<typeof useMapSnapshotCapturer>,
  { loaded = true } = {},
) {
  const basemap = document.createElement('canvas');
  const data = document.createElement('canvas');
  result.mapRef.current = {
    getMap: () => ({ getCanvas: () => basemap, loaded: () => loaded }),
  } as any;
  result.deckRef.current = { deck: { getCanvas: () => data } } as any;
  return { basemap, data };
}

beforeEach(() => {
  registered.length = 0;
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('useMapSnapshotCapturer', () => {
  it('registers under its viewport id and unregisters on unmount', () => {
    const { unmount } = renderHook(() => useMapSnapshotCapturer('map-1', inputs()));

    expect(registered.map((r) => r.id)).toEqual(['map-1']);
    unmount();
    expect(registered[0].unregister).toHaveBeenCalled();
  });

  it('hands out the basemap, then the data canvas', () => {
    const { result } = renderHook(() => useMapSnapshotCapturer('map-1', inputs()));
    const { basemap, data } = attach(result.current);

    expect(registered[0].capturer.canvases()).toEqual([basemap, data]);
  });

  it('is settled only after the camera has been still for the idle window', () => {
    const { result } = renderHook(() => useMapSnapshotCapturer('map-1', inputs()));
    attach(result.current);
    const { capturer } = registered[0];

    expect(capturer.isSettled()).toBe(false);
    jest.advanceTimersByTime(450);
    expect(capturer.isSettled()).toBe(true);
  });

  it('restarts the idle window when the camera moves', () => {
    const { result, rerender } = renderHook(
      (props: MapSettleInputs) => useMapSnapshotCapturer('map-1', props),
      { initialProps: inputs() },
    );
    attach(result.current);
    jest.advanceTimersByTime(450);

    rerender(inputs({ viewState: { longitude: 5, latitude: 5, zoom: 6 } }));

    expect(registered[0].capturer.isSettled()).toBe(false);
  });

  it.each([
    ['a layer is still loading', inputs({ readyLayers: 0 })],
    ['a loaded layer has not drawn', inputs({ renderedLayers: 0 })],
    ['a fit is pending', inputs({ pendingFitRef: { current: true } })],
  ])('is not settled while %s', (_label, props) => {
    const { result } = renderHook(() => useMapSnapshotCapturer('map-1', props));
    attach(result.current);
    jest.advanceTimersByTime(450);

    expect(registered[0].capturer.isSettled()).toBe(false);
  });

  it('is not settled while MapLibre is still loading tiles', () => {
    const { result } = renderHook(() => useMapSnapshotCapturer('map-1', inputs()));
    attach(result.current, { loaded: false });
    jest.advanceTimersByTime(450);

    expect(registered[0].capturer.isSettled()).toBe(false);
  });
});

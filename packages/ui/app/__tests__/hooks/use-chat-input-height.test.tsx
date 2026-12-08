/**
 * Contract under test (hooks/use-chat-input-height.ts):
 *
 * useChatInputHeight(chatInputRef) -> number
 *
 * - Returns 120 (default) until the first successful measurement.
 * - Schedules a measurement ~100ms after mount; if the ref points at a DOM
 *   element the hook measures and updates the returned height (currently a
 *   fixed 25px measurement).
 * - If the ref has no current element, no measurement happens and the
 *   default 120 is retained.
 * - Re-measures on window `resize` events (synchronously, without waiting
 *   for the initial timeout).
 * - Observes the ref element with a ResizeObserver when available, so DOM
 *   size changes also trigger a re-measure.
 * - Cleans up on unmount: cancels the pending timeout, removes the resize
 *   listener, and disconnects the ResizeObserver.
 */

import { renderHook, act } from '@testing-library/react';
import type { RefObject } from 'react';
import { useChatInputHeight } from '@/hooks/use-chat-input-height';

type ROCallback = (
  entries: ResizeObserverEntry[],
  observer: ResizeObserver,
) => void;

describe('useChatInputHeight', () => {
  const OriginalResizeObserver = global.ResizeObserver;

  let observedElements: Element[];
  let observerCallbacks: ROCallback[];
  let disconnectCount: number;

  class CapturingResizeObserver {
    constructor(cb: ROCallback) {
      observerCallbacks.push(cb);
    }
    observe(el: Element) {
      observedElements.push(el);
    }
    unobserve() {}
    disconnect() {
      disconnectCount += 1;
    }
  }

  beforeEach(() => {
    jest.useFakeTimers();
    observedElements = [];
    observerCallbacks = [];
    disconnectCount = 0;
    global.ResizeObserver =
      CapturingResizeObserver as unknown as typeof ResizeObserver;
  });

  afterEach(() => {
    jest.useRealTimers();
    global.ResizeObserver = OriginalResizeObserver;
  });

  function makeRef(withElement: boolean): RefObject<HTMLDivElement | null> {
    return { current: withElement ? document.createElement('div') : null };
  }

  it('returns the default 120px before any measurement runs', () => {
    const ref = makeRef(true);
    const { result } = renderHook(() => useChatInputHeight(ref));
    expect(result.current).toBe(120);
  });

  it('measures the element after the initial 100ms delay', () => {
    const ref = makeRef(true);
    const { result } = renderHook(() => useChatInputHeight(ref));

    // Not yet — the measurement is deferred.
    act(() => {
      jest.advanceTimersByTime(99);
    });
    expect(result.current).toBe(120);

    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(result.current).toBe(25);
  });

  it('keeps the default height when the ref has no element', () => {
    const ref = makeRef(false);
    const { result } = renderHook(() => useChatInputHeight(ref));

    act(() => {
      jest.advanceTimersByTime(500);
    });
    expect(result.current).toBe(120);
  });

  it('re-measures synchronously on window resize (before the timeout fires)', () => {
    const ref = makeRef(true);
    const { result } = renderHook(() => useChatInputHeight(ref));
    expect(result.current).toBe(120);

    act(() => {
      window.dispatchEvent(new Event('resize'));
    });
    expect(result.current).toBe(25);
  });

  it('observes the ref element with ResizeObserver and measures via its callback', () => {
    const ref = makeRef(true);
    const { result } = renderHook(() => useChatInputHeight(ref));

    expect(observedElements).toContain(ref.current);
    expect(observerCallbacks.length).toBeGreaterThan(0);

    // Simulate a DOM size change notification before the timeout fires.
    act(() => {
      observerCallbacks[0](
        [] as ResizeObserverEntry[],
        {} as ResizeObserver,
      );
    });
    expect(result.current).toBe(25);
  });

  it('does not create a ResizeObserver when the ref is empty', () => {
    const ref = makeRef(false);
    renderHook(() => useChatInputHeight(ref));
    expect(observedElements).toHaveLength(0);
  });

  it('cleans up on unmount: disconnects observers, removes the resize listener, and cancels the timeout', () => {
    const addSpy = jest.spyOn(window, 'addEventListener');
    const removeSpy = jest.spyOn(window, 'removeEventListener');
    const setTimeoutSpy = jest.spyOn(global, 'setTimeout');
    const clearTimeoutSpy = jest.spyOn(global, 'clearTimeout');

    const ref = makeRef(true);
    const { result, unmount } = renderHook(() => useChatInputHeight(ref));
    expect(result.current).toBe(120);

    const addedResizeHandlers = addSpy.mock.calls
      .filter(([type]) => type === 'resize')
      .map(([, handler]) => handler);
    expect(addedResizeHandlers.length).toBeGreaterThan(0);

    unmount();
    expect(disconnectCount).toBeGreaterThan(0);

    // Every resize listener the hook registered must be removed with the
    // SAME handler reference (a leaked listener would keep firing after
    // unmount and call setState on an unmounted component).
    const removedResizeHandlers = removeSpy.mock.calls
      .filter(([type]) => type === 'resize')
      .map(([, handler]) => handler);
    for (const handler of addedResizeHandlers) {
      expect(removedResizeHandlers).toContain(handler);
    }

    // The pending 100ms measurement timeout must be cancelled.
    const hookTimeoutIds = setTimeoutSpy.mock.results.map((r) => r.value);
    const clearedIds = clearTimeoutSpy.mock.calls.map(([id]) => id);
    expect(hookTimeoutIds.some((id) => clearedIds.includes(id))).toBe(true);

    addSpy.mockRestore();
    removeSpy.mockRestore();
    setTimeoutSpy.mockRestore();
    clearTimeoutSpy.mockRestore();
  });
});

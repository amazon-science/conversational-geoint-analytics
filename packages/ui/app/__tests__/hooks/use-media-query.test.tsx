/**
 * Contract under test — useMediaQuery(query): boolean
 *
 * 1. Returns the current match state of window.matchMedia(query) on first
 *    render.
 * 2. Subscribes to the media query list's "change" events and re-renders with
 *    the new match state when the viewport crosses the query boundary.
 * 3. Changing the query prop re-subscribes against the new query and reflects
 *    its match state.
 * 4. Unmounting removes the change listener (no leaked subscriptions).
 */

import { renderHook, act } from "@testing-library/react";
import { useMediaQuery } from "@/hooks/use-media-query";

type ChangeListener = (ev: { matches: boolean }) => void;

/**
 * Minimal controllable matchMedia double. `setMatches` flips the state and
 * notifies listeners the way a real MediaQueryList does.
 */
function installMatchMedia(initial: Record<string, boolean>) {
  const state = new Map<string, boolean>(Object.entries(initial));
  const listeners = new Map<string, Set<ChangeListener>>();

  window.matchMedia = jest.fn((query: string) => {
    if (!listeners.has(query)) listeners.set(query, new Set());
    return {
      media: query,
      get matches() {
        return state.get(query) ?? false;
      },
      addEventListener: (type: string, cb: ChangeListener) => {
        if (type === "change") listeners.get(query)!.add(cb);
      },
      removeEventListener: (type: string, cb: ChangeListener) => {
        if (type === "change") listeners.get(query)!.delete(cb);
      },
    };
  }) as any;

  return {
    setMatches(query: string, matches: boolean) {
      state.set(query, matches);
      for (const cb of listeners.get(query) ?? []) cb({ matches });
    },
    listenerCount(query: string) {
      return listeners.get(query)?.size ?? 0;
    },
  };
}

const MOBILE = "(max-width: 768px)";
const DARK = "(prefers-color-scheme: dark)";

describe("useMediaQuery", () => {
  it("returns the initial match state", () => {
    installMatchMedia({ [MOBILE]: true });
    const { result } = renderHook(() => useMediaQuery(MOBILE));
    expect(result.current).toBe(true);
  });

  it("returns false when the query does not match", () => {
    installMatchMedia({ [MOBILE]: false });
    const { result } = renderHook(() => useMediaQuery(MOBILE));
    expect(result.current).toBe(false);
  });

  it("updates when the media query match state changes", () => {
    const mm = installMatchMedia({ [MOBILE]: false });
    const { result } = renderHook(() => useMediaQuery(MOBILE));
    expect(result.current).toBe(false);

    act(() => {
      mm.setMatches(MOBILE, true);
    });
    expect(result.current).toBe(true);

    act(() => {
      mm.setMatches(MOBILE, false);
    });
    expect(result.current).toBe(false);
  });

  it("re-subscribes when the query prop changes", () => {
    const mm = installMatchMedia({ [MOBILE]: true, [DARK]: false });
    const { result, rerender } = renderHook(
      ({ q }: { q: string }) => useMediaQuery(q),
      { initialProps: { q: MOBILE } },
    );
    expect(result.current).toBe(true);

    rerender({ q: DARK });
    expect(result.current).toBe(false);

    // Changes to the NEW query are observed…
    act(() => {
      mm.setMatches(DARK, true);
    });
    expect(result.current).toBe(true);

    // …and the old query no longer drives the hook.
    expect(mm.listenerCount(MOBILE)).toBe(0);
    act(() => {
      mm.setMatches(MOBILE, false);
    });
    expect(result.current).toBe(true);
  });

  it("removes its change listener on unmount", () => {
    const mm = installMatchMedia({ [MOBILE]: false });
    const { unmount } = renderHook(() => useMediaQuery(MOBILE));
    expect(mm.listenerCount(MOBILE)).toBeGreaterThan(0);

    unmount();
    expect(mm.listenerCount(MOBILE)).toBe(0);
  });
});

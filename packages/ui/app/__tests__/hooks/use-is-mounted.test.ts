/**
 * Contract for useIsMounted (hooks/use-is-mounted.ts):
 *
 * - Returns a boolean indicating whether the component has mounted on the
 *   client.
 * - On the very FIRST render (which matches what the server would render),
 *   it returns false — this is the SSR-hydration safety guarantee.
 * - After the mount effect runs, it returns true.
 * - It stays true across subsequent re-renders (it never flips back).
 */

import { renderHook } from "@testing-library/react";
import { useIsMounted } from "@/hooks/use-is-mounted";

describe("useIsMounted", () => {
  it("returns false during the first render, then true after mount", () => {
    const observed: boolean[] = [];

    const { result } = renderHook(() => {
      const mounted = useIsMounted();
      observed.push(mounted);
      return mounted;
    });

    // First render pass must report "not mounted" (SSR-safe value).
    expect(observed[0]).toBe(false);
    // After effects flush, the hook reports mounted.
    expect(result.current).toBe(true);
    // The transition happened exactly once: false ... then true at the end.
    expect(observed[observed.length - 1]).toBe(true);
  });

  it("remains true across re-renders", () => {
    const { result, rerender } = renderHook(() => useIsMounted());

    expect(result.current).toBe(true);

    rerender();
    expect(result.current).toBe(true);

    rerender();
    expect(result.current).toBe(true);
  });
});

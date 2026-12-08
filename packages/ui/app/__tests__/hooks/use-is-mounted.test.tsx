/**
 * Contract for hooks/use-is-mounted.ts (useIsMounted):
 *
 * - Returns a boolean indicating whether the component has mounted on the
 *   client.
 * - During the FIRST render pass (before effects flush — i.e. what the server
 *   and the hydration render see), it returns `false`. This is the
 *   SSR-hydration-safety guarantee callers rely on.
 * - After the mount effect runs, it returns `true`.
 * - It stays `true` across subsequent re-renders (the effect has an empty
 *   dependency array; the value never flips back to false while mounted).
 * - The mount effect runs only once; re-renders do not schedule extra state
 *   updates (no render loops).
 */

import React from 'react';
import { render, act } from '@testing-library/react';
import { useIsMounted } from '@/hooks/use-is-mounted';

/**
 * Probe component that records the value returned by useIsMounted on every
 * render pass, letting us assert on the pre-effect (first render) value —
 * which renderHook alone would hide, since act() flushes effects before
 * result.current is readable.
 */
function makeProbe(log: boolean[]) {
  return function Probe() {
    const mounted = useIsMounted();
    log.push(mounted);
    return <span data-testid="mounted">{String(mounted)}</span>;
  };
}

describe('useIsMounted', () => {
  it('returns false during the initial render pass (SSR/hydration safety)', () => {
    const log: boolean[] = [];
    const Probe = makeProbe(log);

    render(<Probe />);

    // The very first render (what the server / hydration pass would see)
    // must observe false.
    expect(log[0]).toBe(false);
  });

  it('returns true after the component has mounted', () => {
    const log: boolean[] = [];
    const Probe = makeProbe(log);

    const { getByTestId } = render(<Probe />);

    // Effects have flushed by the time render() returns; the committed
    // output reflects the mounted state.
    expect(getByTestId('mounted')).toHaveTextContent('true');
    expect(log[log.length - 1]).toBe(true);
  });

  it('transitions exactly once: false first, then true', () => {
    const log: boolean[] = [];
    const Probe = makeProbe(log);

    render(<Probe />);

    expect(log).toEqual([false, true]);
  });

  it('remains true across subsequent re-renders and does not re-run the mount transition', () => {
    const log: boolean[] = [];
    const Probe = makeProbe(log);

    const { rerender, getByTestId } = render(<Probe />);
    log.length = 0; // ignore the initial mount renders

    act(() => {
      rerender(<Probe />);
    });
    act(() => {
      rerender(<Probe />);
    });

    // Every re-render observes true — the value never flips back to false...
    expect(log.length).toBeGreaterThanOrEqual(2);
    expect(log.every((v) => v === true)).toBe(true);
    expect(getByTestId('mounted')).toHaveTextContent('true');
    // ...and re-renders do not schedule additional state updates (exactly one
    // render per rerender call — no effect-driven extra passes).
    expect(log).toEqual([true, true]);
  });
});

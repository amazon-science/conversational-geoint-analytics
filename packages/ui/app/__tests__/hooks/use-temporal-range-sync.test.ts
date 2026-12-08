/**
 * Contract for useTemporalRangeSync (hooks/use-temporal-range-sync.ts):
 *
 * Given scrubber positions rangeStart/rangeEnd expressed as 0-100 percentages
 * over a temporal window [minTime, minTime + range] (ms epoch), the hook:
 *  - converts each percentage to an absolute timestamp:
 *      t = minTime + (pct / 100) * range
 *  - pushes [startISO, endISO] (ISO-8601 strings) into setTemporalRange
 *  - throttles those pushes to at most one per 100ms: the first runs at once,
 *    and the LAST values always arrive when the period ends
 *  - keeps pushing while the range changes continuously (playback moves it
 *    every 50ms), rather than waiting for the changes to stop
 *  - does nothing at all when keyframeCount === 0 (no data loaded)
 */
import { renderHook } from "@testing-library/react";
import { useTemporalRangeSync } from "@/hooks/use-temporal-range-sync";

type Range = [string, string] | null;

const iso = (ms: number) => new Date(ms).toISOString();

describe("useTemporalRangeSync", () => {
  beforeEach(() => {
    jest.useFakeTimers();
  });
  afterEach(() => {
    jest.useRealTimers();
  });

  function setup(initial: {
    rangeStart: number;
    rangeEnd: number;
    minTime: number;
    range: number;
    keyframeCount: number;
  }) {
    const received: Range[] = [];
    const setTemporalRange = (r: Range) => received.push(r);
    const view = renderHook(
      (props) => useTemporalRangeSync({ ...props, setTemporalRange }),
      { initialProps: initial },
    );
    return { received, ...view };
  }

  const BASE = { minTime: 1_000_000, range: 100_000, keyframeCount: 3 };

  it("pushes the percentage-mapped ISO range straight away", () => {
    const { received } = setup({ ...BASE, rangeStart: 25, rangeEnd: 75 });

    // 25% of 100_000 = 25_000 past minTime; 75% = 75_000 past minTime
    expect(received).toEqual([[iso(1_025_000), iso(1_075_000)]]);
  });

  it("collapses rapid changes and ends on the latest values", () => {
    const { received, rerender } = setup({ ...BASE, rangeStart: 0, rangeEnd: 100 });
    expect(received).toHaveLength(1);

    rerender({ ...BASE, rangeStart: 10, rangeEnd: 100 });
    rerender({ ...BASE, rangeStart: 20, rangeEnd: 100 });
    rerender({ ...BASE, rangeStart: 30, rangeEnd: 90 });
    // Inside the 100ms period: held back
    expect(received).toHaveLength(1);

    jest.advanceTimersByTime(100);
    expect(received).toEqual([
      [iso(1_000_000), iso(1_100_000)],
      [iso(1_030_000), iso(1_090_000)],
    ]);
  });

  it("keeps the store moving during playback-speed changes", () => {
    const { received, rerender } = setup({ ...BASE, rangeStart: 0, rangeEnd: 10 });

    // Playback moves the range every 50ms; over one second that is 20 moves.
    for (let i = 1; i <= 20; i++) {
      jest.advanceTimersByTime(50);
      rerender({ ...BASE, rangeStart: i, rangeEnd: 10 + i });
    }

    // Pushes arrive throughout the run, not only once it stops.
    expect(received.length).toBeGreaterThanOrEqual(9);
    jest.advanceTimersByTime(100);
    expect(received[received.length - 1]).toEqual([iso(1_020_000), iso(1_030_000)]);
  });

  it("does nothing when there are no keyframes", () => {
    const { received } = setup({ ...BASE, rangeStart: 0, rangeEnd: 100, keyframeCount: 0 });
    jest.advanceTimersByTime(1000);
    expect(received).toEqual([]);
  });
});

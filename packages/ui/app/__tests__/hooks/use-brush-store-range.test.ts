/**
 * Contract for useBrushStoreRange (hooks/use-brush-store-range.ts):
 *
 * The selection store owns the temporal range; the brush follows it.
 *  - A range the brush did not write (agent, or set before the Timeline
 *    opened) moves the brush to the matching 0-100 positions.
 *  - Pushes from a brush that has not yet caught up with such a range are
 *    dropped, so the agent's range is not overwritten on mount.
 *  - Once the brush shows the range, its own pushes go through (a drag wins).
 *  - Its own pushes echoing back from the store do not move the brush.
 *  - Nothing happens while keyframeCount === 0.
 */
import { renderHook } from "@testing-library/react";
import { useBrushStoreRange } from "@/hooks/use-brush-store-range";

type Range = [string, string] | null;

const MIN = 1_000_000;
const SPAN = 100_000;
const iso = (pct: number) => new Date(MIN + (pct / 100) * SPAN).toISOString();

function setup(storeRange: Range, brush = { start: 0, end: 100 }, keyframeCount = 3) {
  const starts: number[] = [];
  const ends: number[] = [];
  const pushed: Range[] = [];
  const view = renderHook(
    (props: { storeRange: Range; start: number; end: number }) =>
      useBrushStoreRange({
        storeRange: props.storeRange,
        minTime: MIN,
        range: SPAN,
        keyframeCount,
        rangeStart: props.start,
        rangeEnd: props.end,
        setRangeStart: (v) => starts.push(v),
        setRangeEnd: (v) => ends.push(v),
        setTemporalRange: (r) => pushed.push(r),
      }),
    { initialProps: { storeRange, start: brush.start, end: brush.end } },
  );
  return { starts, ends, pushed, ...view };
}

describe("useBrushStoreRange", () => {
  it("moves the brush to a range already in the store", () => {
    const { starts, ends } = setup([iso(20), iso(60)]);
    expect(starts).toEqual([20]);
    expect(ends).toEqual([60]);
  });

  it("drops the stale brush push, then lets the matching one through", () => {
    const { result, pushed, rerender } = setup([iso(20), iso(60)]);
    result.current([iso(0), iso(100)]);
    expect(pushed).toEqual([]);

    rerender({ storeRange: [iso(20), iso(60)], start: 20, end: 60 });
    result.current([iso(20), iso(60)]);
    expect(pushed).toEqual([[iso(20), iso(60)]]);
  });

  it("lets a user drag win after the agent range was applied", () => {
    const { result, pushed } = setup([iso(20), iso(60)], { start: 20, end: 60 });
    // Brush already shows the range: nothing pending.
    result.current([iso(30), iso(50)]);
    expect(pushed).toEqual([[iso(30), iso(50)]]);
  });

  it("stops dropping pushes once the brush moves for any other reason", () => {
    const { result, pushed, rerender } = setup([iso(20), iso(60)]);
    // Playback moves the brush elsewhere before it shows the agent's range.
    rerender({ storeRange: [iso(20), iso(60)], start: 35, end: 75 });
    result.current([iso(35), iso(75)]);
    expect(pushed).toEqual([[iso(35), iso(75)]]);
  });

  it("follows a later agent change", () => {
    const { starts, ends, rerender } = setup(null);
    rerender({ storeRange: [iso(40), iso(80)], start: 0, end: 100 });
    expect(starts).toEqual([40]);
    expect(ends).toEqual([80]);
  });

  it("ignores the echo of its own push", () => {
    const { result, starts, rerender } = setup(null);
    result.current([iso(10), iso(90)]);
    rerender({ storeRange: [iso(10), iso(90)], start: 10, end: 90 });
    expect(starts).toEqual([]);
  });

  it("resets the brush when the range is cleared elsewhere", () => {
    const { starts, ends, rerender } = setup([iso(20), iso(60)], { start: 20, end: 60 });
    starts.length = 0;
    ends.length = 0;
    rerender({ storeRange: null, start: 20, end: 60 });
    expect(starts).toEqual([0]);
    expect(ends).toEqual([100]);
  });

  it("does nothing without keyframes", () => {
    const { starts, ends } = setup([iso(20), iso(60)], { start: 0, end: 100 }, 0);
    expect(starts).toEqual([]);
    expect(ends).toEqual([]);
  });
});

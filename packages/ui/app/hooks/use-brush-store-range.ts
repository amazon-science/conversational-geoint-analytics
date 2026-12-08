"use client";

import { useCallback, useEffect, useRef } from "react";

type Range = [string, string] | null;

/** ISO strings keep whole milliseconds, so a round trip can drift by a few. */
const DRIFT_MS = 2;

const sameRange = (a: Range, b: Range) =>
  a === b || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);

/**
 * Leaf hook: make the selection store the source of truth for the brush.
 *
 * The brush writes its range to the store (see `useTemporalRangeSync`). This
 * hook reads it back: a range the brush did not write itself (the agent's
 * `set_temporal_range`, or a range set before the Timeline opened) moves the
 * brush to match. Pushes from a brush that has not yet caught up with such a
 * range are dropped, so it is not overwritten on mount; once the brush shows
 * the range, a later user drag wins.
 *
 * Returns the setter to hand to `useTemporalRangeSync`.
 */
export function useBrushStoreRange({
  storeRange,
  minTime,
  range,
  keyframeCount,
  rangeStart,
  rangeEnd,
  setRangeStart,
  setRangeEnd,
  setTemporalRange,
}: {
  storeRange: Range;
  minTime: number;
  range: number;
  keyframeCount: number;
  rangeStart: number;
  rangeEnd: number;
  setRangeStart: (pct: number) => void;
  setRangeEnd: (pct: number) => void;
  setTemporalRange: (range: Range) => void;
}) {
  const lastPushed = useRef<Range>(null);
  // Brush position an external range asked for, until the brush shows it.
  const pending = useRef<[number, number] | null>(null);

  const toPct = useCallback(
    (iso: string) => ((new Date(iso).getTime() - minTime) / range) * 100,
    [minTime, range],
  );

  const tolerancePct = (DRIFT_MS / range) * 100;
  const brush = useRef({ start: rangeStart, end: rangeEnd });
  useEffect(() => {
    brush.current = { start: rangeStart, end: rangeEnd };
    // Only the commit that asked for the move can push a stale range. Any
    // later brush change is the move itself or a newer drag or playback
    // tick, which must win.
    pending.current = null;
  }, [rangeStart, rangeEnd]);
  const near = useCallback(
    (a: number, b: number) => Math.abs(a - b) <= tolerancePct,
    [tolerancePct],
  );

  const moveBrush = useCallback(
    (start: number, end: number) => {
      // Nothing will re-render if the brush is already there.
      pending.current =
        near(brush.current.start, start) && near(brush.current.end, end) ? null : [start, end];
      setRangeStart(start);
      setRangeEnd(end);
    },
    [near, setRangeStart, setRangeEnd],
  );

  useEffect(() => {
    if (keyframeCount === 0) return;
    if (sameRange(storeRange, lastPushed.current)) return;
    lastPushed.current = storeRange;
    if (!storeRange) {
      moveBrush(0, 100);
      return;
    }
    const start = Math.min(100, Math.max(0, toPct(storeRange[0])));
    const end = Math.min(100, Math.max(0, toPct(storeRange[1])));
    if (Number.isNaN(start) || Number.isNaN(end)) return;
    moveBrush(start, end);
  }, [storeRange, keyframeCount, toPct, moveBrush]);

  return useCallback(
    (next: Range) => {
      const wanted = pending.current;
      if (wanted && next) {
        if (!near(toPct(next[0]), wanted[0]) || !near(toPct(next[1]), wanted[1])) return;
        pending.current = null;
      }
      lastPushed.current = next;
      setTemporalRange(next);
    },
    [toPct, near, setTemporalRange],
  );
}

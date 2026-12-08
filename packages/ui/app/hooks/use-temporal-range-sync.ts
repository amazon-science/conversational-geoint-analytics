"use client";

import { useMemo, useEffect } from "react";
import { throttleLatest } from "@/lib/utils/async-utils";

/**
 * Leaf hook: throttled sync of the scrubber range to the global temporal range.
 *
 * Converts the 0-100% range positions to ISO date strings and pushes them
 * into the selection store at most every 100ms, always ending on the latest
 * range. A debounce would never fire during playback, which moves the range
 * every 50ms, so the map would only update once playback stopped.
 */
export function useTemporalRangeSync({
  rangeStart,
  rangeEnd,
  minTime,
  range,
  keyframeCount,
  setTemporalRange,
}: {
  rangeStart: number;
  rangeEnd: number;
  minTime: number;
  range: number;
  keyframeCount: number;
  setTemporalRange: (range: [string, string] | null) => void;
}) {
  const throttledSetTemporalRange = useMemo(
    () => throttleLatest((r: [string, string]) => setTemporalRange(r), 100),
    [setTemporalRange],
  );
  useEffect(() => {
    if (keyframeCount === 0) return;
    const startMs = minTime + (rangeStart / 100) * range;
    const endMs = minTime + (rangeEnd / 100) * range;
    throttledSetTemporalRange([new Date(startMs).toISOString(), new Date(endMs).toISOString()]);
  }, [rangeStart, rangeEnd, minTime, range, keyframeCount, throttledSetTemporalRange]);
}

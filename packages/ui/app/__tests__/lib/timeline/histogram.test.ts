/**
 * Contract for lib/timeline/histogram.ts:
 *  - bucketCounts splits [minMs, maxMs] into equal buckets and counts each
 *    timestamp once; the end of the span lands in the last bucket.
 *  - axisTicks spaces labels evenly with both ends included, at a precision
 *    that suits the span (clock time up to two days, dates beyond).
 *  - formatWindow repeats the date on the end only when the window crosses days.
 */
import { axisTicks, bucketCounts, formatForSpan, formatWindow } from "@/lib/timeline/histogram";

const HOUR = 3_600_000;
const T0 = Date.parse("2026-01-01T00:00:00Z");

describe("bucketCounts", () => {
  it("counts timestamps into equal buckets, the span's end in the last", () => {
    const buckets = bucketCounts([T0, T0 + HOUR, T0 + 2 * HOUR, T0 + 4 * HOUR], T0, T0 + 4 * HOUR, 4);

    expect(buckets.map((b) => b.count)).toEqual([1, 1, 1, 1]);
    expect(buckets[0]).toMatchObject({ startPct: 0, endPct: 25, startMs: T0, endMs: T0 + HOUR });
    expect(buckets[3].endPct).toBe(100);
  });

  it("returns no buckets for no timestamps", () => {
    expect(bucketCounts([], T0, T0 + HOUR, 10)).toEqual([]);
  });

  it("puts every event in one bucket when the span is a single instant", () => {
    expect(bucketCounts([T0, T0], T0, T0, 1).map((b) => b.count)).toEqual([2]);
  });
});

describe("axisTicks", () => {
  it("includes both ends and labels a day-long span with clock times", () => {
    const ticks = axisTicks(T0, T0 + 24 * HOUR, 5);

    expect(ticks.map((t) => t.pct)).toEqual([0, 25, 50, 75, 100]);
    expect(ticks[0].label).toBe(formatForSpan(T0, 24 * HOUR));
    expect(ticks[0].label).toMatch(/\d{1,2}:\d{2}/);
  });

  it("labels a month-long span with dates", () => {
    const span = 30 * 24 * HOUR;
    expect(axisTicks(T0, T0 + span, 2)[1].label).not.toMatch(/\d{1,2}:\d{2}/);
  });
});

describe("formatWindow", () => {
  it("shows the date once for a window within one day", () => {
    const label = formatWindow(T0 + HOUR, T0 + 3 * HOUR);
    expect(label.split("→")[1]).not.toMatch(/[A-Za-z]{3} \d/);
  });

  it("repeats the date when the window crosses days", () => {
    const label = formatWindow(T0 + HOUR, T0 + 30 * HOUR);
    expect(label.split("→")[1]).toMatch(/[A-Za-z]{3} \d/);
  });
});

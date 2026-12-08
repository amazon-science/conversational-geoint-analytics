/**
 * Pure helpers for the Timeline's event histogram and time axis.
 *
 * Positions are percentages (0-100) of the span [minMs, maxMs], the unit the
 * Timeline's range state and the brush already use.
 */

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;

/** One histogram bar: its slice of the span and how many events fall in it. */
export interface HistogramBucket {
  startPct: number;
  endPct: number;
  startMs: number;
  endMs: number;
  count: number;
}

/** An axis label at a position along the span. */
export interface AxisTick {
  pct: number;
  label: string;
}

/**
 * Count event timestamps into `bucketCount` equal-width buckets.
 *
 * Args:
 *   timestamps: Event times, ms since epoch, in any order.
 *   minMs: Start of the span.
 *   maxMs: End of the span; an event at exactly maxMs lands in the last bucket.
 *   bucketCount: Number of buckets (at least 1).
 *
 * Returns:
 *   The buckets in time order, empty when there are no timestamps.
 */
export function bucketCounts(
  timestamps: number[],
  minMs: number,
  maxMs: number,
  bucketCount: number,
): HistogramBucket[] {
  if (timestamps.length === 0) return [];
  const n = Math.max(1, Math.floor(bucketCount));
  const span = maxMs - minMs || 1;
  const counts = new Array<number>(n).fill(0);
  for (const t of timestamps) {
    const i = Math.min(n - 1, Math.max(0, Math.floor(((t - minMs) / span) * n)));
    counts[i]++;
  }
  return counts.map((count, i) => ({
    startPct: (i / n) * 100,
    endPct: ((i + 1) / n) * 100,
    startMs: minMs + (i / n) * span,
    endMs: minMs + ((i + 1) / n) * span,
    count,
  }));
}

/**
 * Format a time for labels at a precision that suits the whole span: clock
 * time for spans up to two days, dates beyond that.
 */
export function formatForSpan(ms: number, spanMs: number): string {
  const d = new Date(ms);
  if (spanMs <= 2 * DAY_MS) {
    return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  }
  if (spanMs <= 120 * DAY_MS) {
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  return d.toLocaleDateString(undefined, { month: "short", year: "numeric" });
}

/**
 * Evenly spaced axis labels across the span, both ends included.
 *
 * Args:
 *   minMs: Start of the span.
 *   maxMs: End of the span.
 *   count: Number of ticks (at least 2).
 */
export function axisTicks(minMs: number, maxMs: number, count = 5): AxisTick[] {
  const n = Math.max(2, Math.floor(count));
  const span = maxMs - minMs;
  return Array.from({ length: n }, (_, i) => {
    const pct = (i / (n - 1)) * 100;
    return { pct, label: formatForSpan(minMs + (pct / 100) * span, span) };
  });
}

/**
 * Label for the selected window, e.g. "Jan 1 03:00 → 09:00". The date is
 * repeated on the end only when the window crosses days.
 */
export function formatWindow(startMs: number, endMs: number): string {
  const s = new Date(startMs);
  const e = new Date(endMs);
  const day = (d: Date) => d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const time = (d: Date) => d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  const sameDay = s.toDateString() === e.toDateString();
  return `${day(s)} ${time(s)} → ${sameDay ? "" : `${day(e)} `}${time(e)}`;
}

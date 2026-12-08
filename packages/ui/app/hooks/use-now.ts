/**
 * Leaf hook: the current epoch millis, re-read on an interval.
 *
 * Relative-time labels ("next in 47s") need a clock, but `Date.now()` in a
 * component body is an impure render read (and lint-banned). This isolates the
 * clock in a leaf hook and turns time into ordinary state, so a countdown stays
 * honest without every consumer re-implementing a timer.
 *
 * The initial value comes from a lazy state initializer (evaluated once per
 * mount, not on every render), so the first paint already has a real clock and
 * the effect only owns the ticking.
 */

import { useState, useEffect } from 'react';

export function useNow(intervalMs = 60_000): number {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);

  return now;
}

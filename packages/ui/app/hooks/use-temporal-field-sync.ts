"use client";

import { useEffect } from "react";

/**
 * Leaf hook: keep the selection store's temporal field equal to the field the
 * timeline is using, and clear the timeline's filter when it unmounts.
 *
 * The map filters by the store's `temporalField`, so the active field —
 * including the default — has to reach the store, not only a field the user
 * picks by hand. Unmounting clears the field and range; otherwise the map
 * stays filtered with no control left to change it.
 */
export function useTemporalFieldSync({
  activeTimeField,
  setTemporalField,
  setTemporalRange,
}: {
  activeTimeField: string | null;
  setTemporalField: (field: string | null) => void;
  setTemporalRange: (range: [string, string] | null) => void;
}) {
  useEffect(() => {
    setTemporalField(activeTimeField);
  }, [activeTimeField, setTemporalField]);

  useEffect(
    () => () => {
      setTemporalField(null);
      setTemporalRange(null);
    },
    [setTemporalField, setTemporalRange],
  );
}

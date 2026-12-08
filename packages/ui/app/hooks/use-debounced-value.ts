"use client";

import { useEffect, useState } from "react";

/**
 * Trailing-edge debounce of a value.
 *
 * For inputs that drive a request: hold the last value until typing pauses,
 * so a search box costs one round-trip per pause instead of one per keystroke.
 */
export function useDebouncedValue<T>(value: T, delayMs: number): T {
    const [debounced, setDebounced] = useState(value);

    useEffect(() => {
        if (value === debounced) return;
        const timer = setTimeout(() => setDebounced(value), delayMs);
        return () => clearTimeout(timer);
        // `debounced` is intentionally excluded: including it would restart the
        // timer on every settle and re-fire the effect in a loop.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [value, delayMs]);

    return debounced;
}

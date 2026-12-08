/**
 * Contract for useDebouncedValue(value, delayMs):
 *
 * - Returns `value` immediately on first render (no initial delay).
 * - Trailing edge: a change is published only after `delayMs` of quiet. Before
 *   the delay elapses the previous value is still returned.
 * - Rapid changes collapse — each new value restarts the timer, so a burst of
 *   N changes costs ONE published update carrying the last value. This is the
 *   property the search box depends on: one request per pause, not per keystroke.
 * - Equality guard: when the incoming value already equals the debounced value,
 *   no timer is scheduled at all (the early return). Without it, a re-render
 *   with an unchanged value would keep rescheduling work forever.
 * - Unmount clears the pending timer, so a value in flight never lands after
 *   teardown.
 * - A change to `delayMs` applies to the pending change (the effect re-runs on
 *   it).
 */
import { renderHook, act } from "@testing-library/react";
import { useDebouncedValue } from "@/hooks/use-debounced-value";

describe("useDebouncedValue", () => {
    beforeEach(() => {
        jest.useFakeTimers();
    });

    afterEach(() => {
        jest.runOnlyPendingTimers();
        jest.useRealTimers();
    });

    it("returns the initial value immediately", () => {
        const { result } = renderHook(() => useDebouncedValue("a", 300));
        expect(result.current).toBe("a");
    });

    it("holds the previous value until the delay elapses", () => {
        const { result, rerender } = renderHook(
            ({ v }) => useDebouncedValue(v, 300),
            { initialProps: { v: "a" } },
        );

        rerender({ v: "b" });
        expect(result.current).toBe("a");

        act(() => {
            jest.advanceTimersByTime(299);
        });
        expect(result.current).toBe("a");

        act(() => {
            jest.advanceTimersByTime(1);
        });
        expect(result.current).toBe("b");
    });

    it("collapses a burst of changes into one update carrying the last value", () => {
        const { result, rerender } = renderHook(
            ({ v }) => useDebouncedValue(v, 300),
            { initialProps: { v: "" } },
        );

        // Each keystroke restarts the timer, so none of the intermediate
        // values is ever published.
        for (const v of ["p", "po", "por", "port"]) {
            rerender({ v });
            act(() => {
                jest.advanceTimersByTime(100);
            });
            expect(result.current).toBe("");
        }

        act(() => {
            jest.advanceTimersByTime(300);
        });
        expect(result.current).toBe("port");
    });

    it("schedules nothing when the value already equals the debounced value", () => {
        const { rerender } = renderHook(({ v }) => useDebouncedValue(v, 300), {
            initialProps: { v: "a" },
        });

        // Settled state: re-rendering with the same value must not arm a timer.
        expect(jest.getTimerCount()).toBe(0);
        rerender({ v: "a" });
        expect(jest.getTimerCount()).toBe(0);

        // A real change arms exactly one, and settling disarms it again.
        rerender({ v: "b" });
        expect(jest.getTimerCount()).toBe(1);
        act(() => {
            jest.advanceTimersByTime(300);
        });
        expect(jest.getTimerCount()).toBe(0);
    });

    it("clears a pending timer on unmount", () => {
        const { rerender, unmount } = renderHook(
            ({ v }) => useDebouncedValue(v, 300),
            { initialProps: { v: "a" } },
        );

        rerender({ v: "b" });
        expect(jest.getTimerCount()).toBe(1);

        unmount();
        expect(jest.getTimerCount()).toBe(0);
    });

    it("applies a changed delay to the pending value", () => {
        const { result, rerender } = renderHook(
            ({ v, d }) => useDebouncedValue(v, d),
            { initialProps: { v: "a", d: 1000 } },
        );

        rerender({ v: "b", d: 1000 });
        act(() => {
            jest.advanceTimersByTime(500);
        });
        expect(result.current).toBe("a");

        // Shortening the delay re-arms the timer from now, at the new duration.
        rerender({ v: "b", d: 50 });
        act(() => {
            jest.advanceTimersByTime(50);
        });
        expect(result.current).toBe("b");
    });
});

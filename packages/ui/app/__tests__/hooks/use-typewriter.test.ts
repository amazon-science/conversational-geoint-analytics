/**
 * Contract for useTypewriter({ title, deletionSpeed, typingSpeed, pauseBetween,
 * onAnimationComplete }) -> { displayedText, isAnimating }:
 *
 * - On initial render, displayedText === title and isAnimating === false; no
 *   timers run and no animation occurs while the title stays the same.
 * - When `title` changes, the hook animates: it deletes the OLD title one
 *   character at a time (one char per `deletionSpeed` ms, last char removed
 *   immediately), pauses `pauseBetween` ms on the empty string, then types the
 *   NEW title one character at a time (one char per `typingSpeed` ms, first
 *   char appears when typing starts).
 * - isAnimating is true for the whole delete/pause/type cycle and flips back
 *   to false exactly when the full new title is displayed.
 * - onAnimationComplete fires exactly once, after the new title is fully typed.
 * - If `title` changes again mid-animation, pending timers for the old
 *   animation are cancelled and a fresh animation runs from the currently
 *   displayed text toward the newest title; the final state shows the newest
 *   title.
 * - On unmount, pending timers are cleared (no state updates after unmount).
 */

import { renderHook, act } from "@testing-library/react";
import { useTypewriter } from "@/hooks/use-typewriter";

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

const defaults = { deletionSpeed: 50, typingSpeed: 80, pauseBetween: 200 };

function renderTypewriter(initialTitle: string, extra?: Partial<Parameters<typeof useTypewriter>[0]>) {
  return renderHook(({ title }) => useTypewriter({ title, ...defaults, ...extra }), {
    initialProps: { title: initialTitle },
  });
}

describe("useTypewriter", () => {
  it("shows the initial title without animating", () => {
    const { result } = renderTypewriter("Hello");

    expect(result.current.displayedText).toBe("Hello");
    expect(result.current.isAnimating).toBe(false);

    // Advancing time changes nothing when the title never changed
    act(() => {
      jest.advanceTimersByTime(10_000);
    });
    expect(result.current.displayedText).toBe("Hello");
    expect(result.current.isAnimating).toBe(false);
  });

  it("does not animate when rerendered with the same title", () => {
    const { result, rerender } = renderTypewriter("Same");

    rerender({ title: "Same" });
    expect(result.current.isAnimating).toBe(false);
    expect(result.current.displayedText).toBe("Same");
  });

  it("deletes the old title character by character at deletionSpeed", () => {
    const { result, rerender } = renderTypewriter("abc");

    act(() => {
      rerender({ title: "xy" });
    });

    // Effect starts deletion synchronously: last char removed immediately
    expect(result.current.isAnimating).toBe(true);
    expect(result.current.displayedText).toBe("ab");

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.displayedText).toBe("a");

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.displayedText).toBe("");
    expect(result.current.isAnimating).toBe(true);
  });

  it("pauses for pauseBetween after deleting, then types the new title at typingSpeed", () => {
    const { result, rerender } = renderTypewriter("ab");

    act(() => {
      rerender({ title: "xyz" });
    });

    // Finish deletion: "a" -> "" takes 2 more steps of 50ms after immediate "a"... walk it fully
    act(() => {
      jest.advanceTimersByTime(50); // "" reached
    });
    expect(result.current.displayedText).toBe("");

    // 50ms tick fires deleteChars with charIndex -1 which schedules the pause
    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.displayedText).toBe("");

    // Not yet past the pause: still empty
    act(() => {
      jest.advanceTimersByTime(199);
    });
    expect(result.current.displayedText).toBe("");

    // Pause elapses -> first character typed
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(result.current.displayedText).toBe("x");
    expect(result.current.isAnimating).toBe(true);

    act(() => {
      jest.advanceTimersByTime(80);
    });
    expect(result.current.displayedText).toBe("xy");

    act(() => {
      jest.advanceTimersByTime(80);
    });
    expect(result.current.displayedText).toBe("xyz");
    // Full text shown but the completion step fires on the next timeout
    act(() => {
      jest.advanceTimersByTime(80);
    });
    expect(result.current.displayedText).toBe("xyz");
    expect(result.current.isAnimating).toBe(false);
  });

  it("fires onAnimationComplete exactly once, after the new title is fully typed", () => {
    const onAnimationComplete = jest.fn();
    const { result, rerender } = renderHook(
      ({ title }) => useTypewriter({ title, ...defaults, onAnimationComplete }),
      { initialProps: { title: "ab" } },
    );

    act(() => {
      rerender({ title: "cd" });
    });

    // Before the animation is done, no completion callback
    act(() => {
      jest.advanceTimersByTime(100); // still deleting/pausing
    });
    expect(onAnimationComplete).not.toHaveBeenCalled();
    expect(result.current.isAnimating).toBe(true);

    // Run everything to the end
    act(() => {
      jest.runAllTimers();
    });
    expect(result.current.displayedText).toBe("cd");
    expect(result.current.isAnimating).toBe(false);
    expect(onAnimationComplete).toHaveBeenCalledTimes(1);
  });

  it("does not re-animate after completion when rerendered with the final title", () => {
    const { result, rerender } = renderTypewriter("one");

    act(() => {
      rerender({ title: "two" });
    });
    act(() => {
      jest.runAllTimers();
    });
    expect(result.current.displayedText).toBe("two");

    // Rerender with same (now-previous) title: nothing happens
    act(() => {
      rerender({ title: "two" });
    });
    expect(result.current.isAnimating).toBe(false);
    act(() => {
      jest.advanceTimersByTime(10_000);
    });
    expect(result.current.displayedText).toBe("two");
  });

  it("deletes from the CURRENT title on a subsequent change (previous title is committed on completion)", () => {
    const { result, rerender } = renderTypewriter("one");

    act(() => {
      rerender({ title: "two" });
    });
    act(() => {
      jest.runAllTimers();
    });
    expect(result.current.displayedText).toBe("two");

    // Second animation must delete from "two", not the original "one"
    act(() => {
      rerender({ title: "six" });
    });
    expect(result.current.displayedText).toBe("tw");
    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.displayedText).toBe("t");
    act(() => {
      jest.runAllTimers();
    });
    expect(result.current.displayedText).toBe("six");
  });

  it("restarts the animation when the title changes mid-animation and settles on the newest title", () => {
    const { result, rerender } = renderTypewriter("first");

    act(() => {
      rerender({ title: "second" });
    });
    expect(result.current.isAnimating).toBe(true);

    // Interrupt partway through the delete phase
    act(() => {
      jest.advanceTimersByTime(100);
    });
    act(() => {
      rerender({ title: "third" });
    });
    expect(result.current.isAnimating).toBe(true);

    act(() => {
      jest.runAllTimers();
    });
    expect(result.current.displayedText).toBe("third");
    expect(result.current.isAnimating).toBe(false);
  });

  it("clears pending timers on unmount (no timers left running)", () => {
    const { rerender, unmount } = renderTypewriter("aaa");

    act(() => {
      rerender({ title: "bbb" });
    });
    expect(jest.getTimerCount()).toBeGreaterThan(0);

    unmount();
    expect(jest.getTimerCount()).toBe(0);
  });
});

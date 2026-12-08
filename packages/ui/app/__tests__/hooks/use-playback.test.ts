/**
 * Contract for usePlayback({ playing, setPlaying, setRangeStart, setRangeEnd })
 * -> { playhead, setPlayhead, togglePlay }:
 *
 * - playhead starts at 0 and is directly settable via setPlayhead.
 * - While playing === true, an interval ticks every 50ms advancing playhead by
 *   0.5 (percent) per tick, and on each tick the visible range follows the
 *   playhead: setRangeStart(0) and setRangeEnd(next playhead).
 * - When the next playhead value would exceed 100, playback stops:
 *   setPlaying(false) is called, playhead resets to 0, and the range is NOT
 *   updated for that final tick.
 * - While playing === false, no ticking occurs (playhead stays put) and no
 *   range updates happen.
 * - togglePlay() requests the inverse of the current `playing` prop via
 *   setPlaying (the parent owns the playing state).
 * - Unmounting or flipping playing to false clears the interval (no leaks,
 *   no further ticks).
 */

import { renderHook, act } from "@testing-library/react";
import { usePlayback } from "@/hooks/use-playback";

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

function setup(playing: boolean) {
  const setPlaying = jest.fn();
  const setRangeStart = jest.fn();
  const setRangeEnd = jest.fn();
  const hook = renderHook(
    ({ playing }) => usePlayback({ playing, setPlaying, setRangeStart, setRangeEnd }),
    { initialProps: { playing } },
  );
  return { ...hook, setPlaying, setRangeStart, setRangeEnd };
}

describe("usePlayback", () => {
  it("starts with playhead 0 and does not tick while paused", () => {
    const { result, setRangeEnd } = setup(false);

    expect(result.current.playhead).toBe(0);
    act(() => {
      jest.advanceTimersByTime(5000);
    });
    expect(result.current.playhead).toBe(0);
    expect(setRangeEnd).not.toHaveBeenCalled();
  });

  it("setPlayhead updates the playhead directly", () => {
    const { result } = setup(false);

    act(() => {
      result.current.setPlayhead(42);
    });
    expect(result.current.playhead).toBe(42);
  });

  it("advances playhead by 0.5 every 50ms while playing and follows with the range", () => {
    const { result, setRangeStart, setRangeEnd } = setup(true);

    // No tick before the first 50ms elapse
    act(() => {
      jest.advanceTimersByTime(49);
    });
    expect(result.current.playhead).toBe(0);

    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(result.current.playhead).toBe(0.5);
    expect(setRangeStart).toHaveBeenLastCalledWith(0);
    expect(setRangeEnd).toHaveBeenLastCalledWith(0.5);

    act(() => {
      jest.advanceTimersByTime(150);
    });
    expect(result.current.playhead).toBe(2);
    expect(setRangeEnd).toHaveBeenLastCalledWith(2);
    // 4 ticks total => 4 range updates
    expect(setRangeEnd).toHaveBeenCalledTimes(4);
    expect(setRangeStart).toHaveBeenCalledTimes(4);
  });

  it("ticks past 100 stop playback and reset playhead to 0 without a range update", () => {
    const { result, setPlaying, setRangeStart, setRangeEnd } = setup(true);

    // Jump near the end so the next tick overflows
    act(() => {
      result.current.setPlayhead(100);
    });
    setRangeStart.mockClear();
    setRangeEnd.mockClear();

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(setPlaying).toHaveBeenCalledWith(false);
    expect(result.current.playhead).toBe(0);
    // The overflow tick must not move the range
    expect(setRangeStart).not.toHaveBeenCalled();
    expect(setRangeEnd).not.toHaveBeenCalled();
  });

  it("a tick landing exactly on 100 still plays (boundary is > 100, not >=)", () => {
    const { result, setPlaying, setRangeEnd } = setup(true);

    act(() => {
      result.current.setPlayhead(99.5);
    });

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.playhead).toBe(100);
    expect(setRangeEnd).toHaveBeenLastCalledWith(100);
    expect(setPlaying).not.toHaveBeenCalled();
  });

  it("stops ticking when playing flips to false and keeps the playhead position", () => {
    const { result, rerender, setRangeEnd } = setup(true);

    act(() => {
      jest.advanceTimersByTime(100); // 2 ticks -> playhead 1
    });
    expect(result.current.playhead).toBe(1);

    rerender({ playing: false });
    setRangeEnd.mockClear();
    act(() => {
      jest.advanceTimersByTime(5000);
    });
    expect(result.current.playhead).toBe(1);
    expect(setRangeEnd).not.toHaveBeenCalled();
  });

  it("resumes ticking from the current playhead when playing flips back to true", () => {
    const { result, rerender } = setup(true);

    act(() => {
      jest.advanceTimersByTime(100); // playhead 1
    });
    rerender({ playing: false });
    rerender({ playing: true });

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.playhead).toBe(1.5);
  });

  it("togglePlay requests the inverse of the current playing prop", () => {
    const paused = setup(false);
    act(() => {
      paused.result.current.togglePlay();
    });
    expect(paused.setPlaying).toHaveBeenCalledWith(true);

    const playing = setup(true);
    act(() => {
      playing.result.current.togglePlay();
    });
    expect(playing.setPlaying).toHaveBeenCalledWith(false);
  });

  it("clears the interval on unmount", () => {
    const { unmount } = setup(true);

    expect(jest.getTimerCount()).toBe(1);
    unmount();
    expect(jest.getTimerCount()).toBe(0);
  });

  describe("with a window narrower than the full span", () => {
    function setupWindow(windowWidth: number) {
      const setPlaying = jest.fn();
      const setRangeStart = jest.fn();
      const setRangeEnd = jest.fn();
      const hook = renderHook(() =>
        usePlayback({ playing: true, setPlaying, setRangeStart, setRangeEnd, windowWidth }),
      );
      return { ...hook, setRangeStart, setRangeEnd };
    }

    it("slides the range start along with the playhead", () => {
      const { result, setRangeStart, setRangeEnd } = setupWindow(10);
      act(() => {
        result.current.setPlayhead(30);
      });
      act(() => {
        jest.advanceTimersByTime(50);
      });
      expect(setRangeStart).toHaveBeenLastCalledWith(20.5);
      expect(setRangeEnd).toHaveBeenLastCalledWith(30.5);
    });

    it("clamps the range start at 0 near the beginning", () => {
      const { setRangeStart, setRangeEnd } = setupWindow(10);
      act(() => {
        jest.advanceTimersByTime(50);
      });
      expect(setRangeStart).toHaveBeenLastCalledWith(0);
      expect(setRangeEnd).toHaveBeenLastCalledWith(0.5);
    });
  });

  it("advances faster at a higher speed", () => {
    const setPlaying = jest.fn();
    const setRangeStart = jest.fn();
    const setRangeEnd = jest.fn();
    renderHook(() =>
      usePlayback({ playing: true, setPlaying, setRangeStart, setRangeEnd, speed: 4 }),
    );
    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(setRangeEnd).toHaveBeenLastCalledWith(2);
  });
});

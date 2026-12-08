/**
 * Contract for usePlayback({ playing, setPlaying, setRangeStart, setRangeEnd }):
 *
 * - Returns { playhead, setPlayhead, togglePlay } with playhead starting at 0.
 * - While `playing` is true, an interval ticks every 50ms and advances the
 *   playhead by 0.5 (percent) per tick; on each tick it calls setRangeStart(0)
 *   and setRangeEnd(<new playhead>) so the visible range follows playback.
 * - When the playhead would exceed 100, playback stops: setPlaying(false) is
 *   invoked and the playhead resets to 0 (range setters are NOT called for
 *   that final tick).
 * - When `playing` is false, no ticking occurs (playhead stays put).
 * - togglePlay() calls setPlaying with the negation of the current `playing`
 *   prop.
 * - setPlayhead allows external scrubbing to any value.
 * - Unmounting clears the interval (no further updates / no timer leaks).
 */
import { renderHook, act } from "@testing-library/react";
import { usePlayback } from "@/hooks/use-playback";

describe("usePlayback", () => {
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
      (props: { playing: boolean }) =>
        usePlayback({
          playing: props.playing,
          setPlaying,
          setRangeStart,
          setRangeEnd,
        }),
      { initialProps: { playing } },
    );
    return { ...hook, setPlaying, setRangeStart, setRangeEnd };
  }

  it("starts with playhead at 0 and does not tick while paused", () => {
    const { result, setRangeEnd } = setup(false);
    expect(result.current.playhead).toBe(0);

    act(() => {
      jest.advanceTimersByTime(5000);
    });

    expect(result.current.playhead).toBe(0);
    expect(setRangeEnd).not.toHaveBeenCalled();
  });

  it("advances playhead by 0.5 every 50ms while playing and follows with the range", () => {
    const { result, setRangeStart, setRangeEnd } = setup(true);

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.playhead).toBe(0.5);
    expect(setRangeStart).toHaveBeenLastCalledWith(0);
    expect(setRangeEnd).toHaveBeenLastCalledWith(0.5);

    act(() => {
      jest.advanceTimersByTime(150); // 3 more ticks
    });
    expect(result.current.playhead).toBe(2);
    expect(setRangeEnd).toHaveBeenLastCalledWith(2);
    // 4 ticks total, one range update per tick
    expect(setRangeEnd).toHaveBeenCalledTimes(4);
  });

  it("stops and resets to 0 when the playhead would pass 100", () => {
    const { result, setPlaying, setRangeEnd } = setup(true);

    // Scrub near the end
    act(() => {
      result.current.setPlayhead(99.8);
    });

    // Next tick: 99.8 + 0.5 = 100.3 > 100 → stop, reset to 0
    act(() => {
      jest.advanceTimersByTime(50);
    });

    expect(setPlaying).toHaveBeenCalledWith(false);
    expect(result.current.playhead).toBe(0);
    // The overflow tick must not push the range past the end
    expect(setRangeEnd).not.toHaveBeenCalled();
  });

  it("allows a tick that lands exactly on 100", () => {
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

  it("togglePlay negates the current playing prop", () => {
    const { result, setPlaying, rerender } = setup(false);

    act(() => {
      result.current.togglePlay();
    });
    expect(setPlaying).toHaveBeenLastCalledWith(true);

    rerender({ playing: true });
    act(() => {
      result.current.togglePlay();
    });
    expect(setPlaying).toHaveBeenLastCalledWith(false);
  });

  it("stops ticking when playing flips to false and resumes from the same playhead", () => {
    const { result, rerender } = setup(true);

    act(() => {
      jest.advanceTimersByTime(100); // 2 ticks → 1.0
    });
    expect(result.current.playhead).toBe(1);

    rerender({ playing: false });
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(result.current.playhead).toBe(1);

    rerender({ playing: true });
    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(result.current.playhead).toBe(1.5);
  });

  it("clears the interval on unmount", () => {
    const { unmount, setRangeEnd } = setup(true);

    act(() => {
      jest.advanceTimersByTime(50);
    });
    expect(setRangeEnd).toHaveBeenCalledTimes(1);

    unmount();

    act(() => {
      jest.advanceTimersByTime(500);
    });
    expect(setRangeEnd).toHaveBeenCalledTimes(1);
    expect(jest.getTimerCount()).toBe(0);
  });
});

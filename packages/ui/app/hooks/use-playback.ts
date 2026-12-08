"use client";

import { useState, useEffect, useCallback, useRef } from "react";

const PLAYBACK_STEP_PERCENT = 0.5;
const PLAYBACK_INTERVAL_MS = 50;

interface UsePlaybackOptions {
  playing: boolean;
  setPlaying: (playing: boolean) => void;
  setRangeStart: (v: number) => void;
  setRangeEnd: (v: number) => void;
  /**
   * Width of the visible range while playing, in percent of the full span.
   * 100 (the default) grows the range from the start, so points pile up;
   * anything smaller slides a window of that width along with the playhead.
   */
  windowWidth?: number;
  /** Playback speed multiplier; 1 crosses the whole span in 10 seconds. */
  speed?: number;
}

interface UsePlaybackReturn {
  playhead: number;
  setPlayhead: (v: number) => void;
  togglePlay: () => void;
}

/**
 * Manages timeline playback — interval ticking and range tracking.
 *
 * The playhead is the end of the visible range. Each tick moves it forward and
 * sets the range to `[playhead - windowWidth, playhead]` (clamped at 0), or to
 * `[0, playhead]` when the window is the full span.
 */
export function usePlayback({
  playing,
  setPlaying,
  setRangeStart,
  setRangeEnd,
  windowWidth = 100,
  speed = 1,
}: UsePlaybackOptions): UsePlaybackReturn {
  const [playhead, setPlayhead] = useState(0);
  const playIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (playing) {
      playIntervalRef.current = setInterval(() => {
        setPlayhead((p) => {
          const next = p + PLAYBACK_STEP_PERCENT * speed;
          if (next > 100) {
            setPlaying(false);
            return 0;
          }
          setRangeStart(windowWidth >= 100 ? 0 : Math.max(0, next - windowWidth));
          setRangeEnd(next);
          return next;
        });
      }, PLAYBACK_INTERVAL_MS);
    } else if (playIntervalRef.current) {
      clearInterval(playIntervalRef.current);
      playIntervalRef.current = null;
    }
    return () => {
      if (playIntervalRef.current) {
        clearInterval(playIntervalRef.current);
        playIntervalRef.current = null;
      }
    };
  }, [playing, setPlaying, setRangeStart, setRangeEnd, windowWidth, speed]);

  const togglePlay = useCallback(() => {
    setPlaying(!playing);
  }, [playing, setPlaying]);

  return { playhead, setPlayhead, togglePlay };
}

"use client";

import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import type { HistogramBucket } from "@/lib/timeline/histogram";

/** Narrowest window the brush allows, in percent of the span. */
const MIN_WIDTH_PCT = 1;
const SMALL_STEP_PCT = 1;
const LARGE_STEP_PCT = 10;

type DragMode = "move" | "start" | "end";

interface Drag {
  mode: DragMode;
  originPct: number;
  start0: number;
  end0: number;
}

interface TimeBrushProps {
  /** Event counts per time bucket, in time order. */
  buckets: HistogramBucket[];
  /** Window start, percent of the span. */
  start: number;
  /** Window end, percent of the span. */
  end: number;
  /** Called with the new window while the user drags, clicks or uses keys. */
  onChange: (start: number, end: number) => void;
  /** Spoken/tooltip label for a position, e.g. its time. */
  labelFor: (pct: number) => string;
  /** Tooltip label for a bucket, e.g. "03:00–04:00". */
  bucketLabel: (bucket: HistogramBucket) => string;
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/**
 * Event-count histogram with a draggable window over it.
 *
 * Drag the shaded band to move the window, drag either edge to resize it, or
 * click a bar to centre the window there. Both edges and the band are
 * keyboard sliders: arrows step 1%, PageUp/PageDown 10%, Home/End jump.
 */
export function TimeBrush({ buckets, start, end, onChange, labelFor, bucketLabel }: TimeBrushProps) {
  const trackRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<Drag | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);
  const maxCount = Math.max(1, ...buckets.map((b) => b.count));
  const width = end - start;

  const pctAt = (clientX: number) => {
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return 0;
    return clamp(((clientX - rect.left) / rect.width) * 100, 0, 100);
  };

  const apply = (mode: DragMode, s0: number, e0: number, delta: number) => {
    if (mode === "move") {
      const shift = clamp(delta, -s0, 100 - e0);
      onChange(s0 + shift, e0 + shift);
    } else if (mode === "start") {
      onChange(clamp(s0 + delta, 0, e0 - MIN_WIDTH_PCT), e0);
    } else {
      onChange(s0, clamp(e0 + delta, s0 + MIN_WIDTH_PCT, 100));
    }
  };

  // One handler for the band and both edges; each element names its mode in
  // data-drag, so no per-mode handler has to be built during render.
  const beginDrag = (e: PointerEvent<HTMLDivElement>) => {
    e.stopPropagation();
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const mode = e.currentTarget.dataset.drag as DragMode;
    dragRef.current = { mode, originPct: pctAt(e.clientX), start0: start, end0: end };
  };

  const onDragMove = (e: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    apply(drag.mode, drag.start0, drag.end0, pctAt(e.clientX) - drag.originPct);
  };

  const endDrag = () => {
    dragRef.current = null;
  };

  const centreOn = (pct: number) => {
    const s = clamp(pct - width / 2, 0, 100 - width);
    onChange(s, s + width);
  };

  const onKey = (mode: DragMode) => (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === "PageUp" || e.key === "PageDown" ? LARGE_STEP_PCT : SMALL_STEP_PCT;
    let delta: number;
    switch (e.key) {
      case "ArrowRight":
      case "ArrowUp":
      case "PageUp":
        delta = step;
        break;
      case "ArrowLeft":
      case "ArrowDown":
      case "PageDown":
        delta = -step;
        break;
      case "Home":
        delta = -100;
        break;
      case "End":
        delta = 100;
        break;
      default:
        return;
    }
    e.preventDefault();
    apply(mode, start, end, delta);
  };

  const hoveredBucket = hovered === null ? null : buckets[hovered];

  return (
    <div className="relative h-[56px] select-none">
      {hoveredBucket && (
        <div
          className="absolute -top-[22px] z-20 -translate-x-1/2 whitespace-nowrap rounded bg-surface-elevated px-1.5 py-0.5 text-[9px] text-content-secondary shadow-sm border border-border pointer-events-none"
          style={{ left: `${(hoveredBucket.startPct + hoveredBucket.endPct) / 2}%` }}
          role="tooltip"
        >
          <span className="font-semibold text-foreground tabular-nums">{hoveredBucket.count}</span>
          {" events · "}
          {bucketLabel(hoveredBucket)}
        </div>
      )}

      <div
        ref={trackRef}
        className="absolute inset-0 flex items-end gap-[2px] border-b border-border"
        onPointerLeave={() => setHovered(null)}
      >
        {buckets.map((b, i) => {
          const inWindow = b.endPct > start && b.startPct < end;
          const heightPct = b.count === 0 ? 0 : Math.max(6, (b.count / maxCount) * 100);
          return (
            // The column is the hit target, taller than the bar it holds.
            <div
              key={i}
              data-testid="time-brush-bucket"
              className="relative flex h-full flex-1 cursor-pointer items-end"
              onPointerEnter={() => setHovered(i)}
              onClick={() => centreOn((b.startPct + b.endPct) / 2)}
            >
              <div
                className={`w-full rounded-t-[4px] transition-colors ${
                  inWindow ? "bg-primary" : "bg-primary/25"
                } ${hovered === i ? "brightness-110" : ""}`}
                style={{ height: `${heightPct}%` }}
              />
            </div>
          );
        })}
      </div>

      {/* The window: move by dragging the band, resize by its edges. */}
      <div
        role="slider"
        tabIndex={0}
        aria-label="Time window"
        aria-valuemin={0}
        aria-valuemax={100 - width}
        aria-valuenow={Math.round(start)}
        aria-valuetext={`${labelFor(start)} to ${labelFor(end)}`}
        className="absolute top-0 bottom-0 z-10 cursor-grab rounded-sm border-x-2 border-primary bg-primary/15 outline-none focus-visible:ring-2 focus-visible:ring-primary/50 active:cursor-grabbing"
        style={{ left: `${start}%`, width: `${width}%` }}
        data-drag="move"
        onPointerDown={beginDrag}
        onPointerMove={onDragMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onKeyDown={onKey("move")}
      >
        {(["start", "end"] as const).map((edge) => (
          <div
            key={edge}
            role="slider"
            tabIndex={0}
            aria-label={edge === "start" ? "Window start" : "Window end"}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(edge === "start" ? start : end)}
            aria-valuetext={labelFor(edge === "start" ? start : end)}
            className={`absolute top-0 bottom-0 w-[12px] cursor-ew-resize outline-none focus-visible:bg-primary/30 ${
              edge === "start" ? "-left-[7px]" : "-right-[7px]"
            }`}
            data-drag={edge}
            onPointerDown={beginDrag}
            onPointerMove={onDragMove}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            onKeyDown={(e) => {
              e.stopPropagation();
              onKey(edge)(e);
            }}
          >
            <div className="absolute left-1/2 top-1/2 h-[16px] w-[4px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-primary" />
          </div>
        ))}
      </div>
    </div>
  );
}

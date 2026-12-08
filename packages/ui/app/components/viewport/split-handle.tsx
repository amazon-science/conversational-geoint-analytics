"use client";

import { useCallback, useRef } from "react";
import type { SplitDirection } from "@/lib/types/viewport-types";

const SNAP_PX = 8;

/**
 * Collect all split boundary pixel positions in the given axis,
 * excluding the handle being dragged.
 */
function collectSnapLines(
  axis: "x" | "y",
  excludeHandle: HTMLElement,
): number[] {
  const lines: number[] = [];

  // Horizontal splits create X-axis boundaries
  // Vertical splits create Y-axis boundaries
  const selector =
    axis === "x"
      ? "[data-split-dir='horizontal']"
      : "[data-split-dir='vertical']";

  const handles = document.querySelectorAll<HTMLElement>(selector);
  for (const h of handles) {
    if (h === excludeHandle) continue;
    const rect = h.getBoundingClientRect();
    lines.push(
      axis === "x"
        ? rect.left + rect.width / 2
        : rect.top + rect.height / 2,
    );
  }

  return lines;
}

interface SplitHandleProps {
  direction: SplitDirection;
  onResize: (ratio: number) => void;
}

export function SplitHandle({ direction, onResize }: SplitHandleProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);

  const handlePointerDown = useCallback(
    (e: React.PointerEvent) => {
      e.preventDefault();
      e.stopPropagation();
      dragging.current = true;

      const handle = e.currentTarget as HTMLElement;
      handle.setPointerCapture(e.pointerId);

      const parent = containerRef.current?.parentElement;
      if (!parent) return;

      const rect = parent.getBoundingClientRect();
      const isH = direction === "horizontal";
      const axis = isH ? "x" : "y";

      // Collect snap lines once at drag start
      const snapLines = collectSnapLines(axis, containerRef.current!);

      const onPointerMove = (ev: PointerEvent) => {
        if (!dragging.current) return;

        const pos = isH ? ev.clientX : ev.clientY;
        const origin = isH ? rect.left : rect.top;
        const size = isH ? rect.width : rect.height;

        let ratio = (pos - origin) / size;

        // Snap to nearest layout line within threshold
        for (const line of snapLines) {
          if (Math.abs(pos - line) < SNAP_PX) {
            ratio = (line - origin) / size;
            break;
          }
        }

        onResize(ratio);
      };

      const onPointerUp = () => {
        dragging.current = false;
        handle.releasePointerCapture(e.pointerId);
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onPointerUp);
      };

      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", onPointerUp);
    },
    [direction, onResize],
  );

  const isHorizontal = direction === "horizontal";

  return (
    <div
      ref={containerRef}
      data-split-dir={direction}
      onPointerDown={handlePointerDown}
      className={`shrink-0 z-20 ${
        isHorizontal
          ? "w-2 cursor-col-resize -mx-1"
          : "h-2 cursor-row-resize -my-1"
      }`}
    />
  );
}

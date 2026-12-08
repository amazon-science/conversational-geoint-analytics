"use client";

import { useState, useRef, useCallback, Suspense } from "react";
import { Minus, GripVertical } from "lucide-react";
import { useViewportStore } from "@/lib/store";
import { VIEWPORT_LABELS } from "@/lib/types/viewport-types";
import { ViewportContent } from "@/components/viewport/viewport-registry";
import {
  FLOATING_VIEWPORT_ID,
  type FloatingViewportState,
} from "@/lib/store/viewport-slice";

type Edge = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";

const INITIAL_POSITION = { x: 80, y: 80 };
const INITIAL_SIZE = { w: 507, h: 400 };
const MIN_WIDTH = 280;
const MIN_HEIGHT = 180;

const edgeCursors: Record<Edge, string> = {
  n: "cursor-ns-resize",
  s: "cursor-ns-resize",
  e: "cursor-ew-resize",
  w: "cursor-ew-resize",
  ne: "cursor-nesw-resize",
  nw: "cursor-nwse-resize",
  se: "cursor-nwse-resize",
  sw: "cursor-nesw-resize",
};

export function FloatingViewport({ type, state }: FloatingViewportState) {
  const closeFloatingViewport = useViewportStore((s) => s.closeFloatingViewport);
  const [position, setPosition] = useState(INITIAL_POSITION);
  const [size, setSize] = useState(INITIAL_SIZE);
  const dragging = useRef(false);
  const dragOffset = useRef({ x: 0, y: 0 });

  const label = VIEWPORT_LABELS[type] || type;

  const handlePointerDown = useCallback((e: React.PointerEvent) => {
    dragging.current = true;
    dragOffset.current = {
      x: e.clientX - position.x,
      y: e.clientY - position.y,
    };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  }, [position]);

  const handlePointerMove = useCallback((e: React.PointerEvent) => {
    if (!dragging.current) return;
    setPosition({
      x: e.clientX - dragOffset.current.x,
      y: e.clientY - dragOffset.current.y,
    });
  }, []);

  const handlePointerUp = useCallback(() => {
    dragging.current = false;
  }, []);

  const startEdgeResize = useCallback((e: React.PointerEvent, edge: Edge) => {
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startY = e.clientY;
    const startW = size.w;
    const startH = size.h;
    const startPosX = position.x;
    const startPosY = position.y;
    const el = e.currentTarget as HTMLElement;
    el.setPointerCapture(e.pointerId);

    const onMove = (ev: PointerEvent) => {
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      let newW = startW;
      let newH = startH;
      let newX = startPosX;
      let newY = startPosY;

      if (edge.includes("e")) newW = Math.max(MIN_WIDTH, startW + dx);
      if (edge.includes("w")) { newW = Math.max(MIN_WIDTH, startW - dx); newX = startPosX + (startW - newW); }
      if (edge.includes("s")) newH = Math.max(MIN_HEIGHT, startH + dy);
      if (edge.includes("n")) { newH = Math.max(MIN_HEIGHT, startH - dy); newY = startPosY + (startH - newH); }

      setSize({ w: newW, h: newH });
      setPosition({ x: newX, y: newY });
    };
    const onUp = () => {
      el.releasePointerCapture(e.pointerId);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }, [size, position]);

  return (
    <div
      className="fixed z-50"
      data-floating-viewport
      style={{
        left: position.x,
        top: position.y,
        width: size.w,
        height: size.h,
      }}
    >
      <div className="flex flex-col h-full w-full rounded-lg overflow-hidden bg-card border border-border shadow-xl">
        <div
          className="relative z-10 flex items-center h-[36px] shrink-0 px-3 gap-2 cursor-move select-none bg-chrome border-b border-chrome-border"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
        >
          <span className="text-[11px] font-semibold text-foreground">
            {label}
          </span>
          <div className="flex-1" />
          <button
            onPointerDown={(e) => e.stopPropagation()}
            onClick={closeFloatingViewport}
            className="flex items-center justify-center w-[24px] h-[24px] rounded text-content-tertiary hover:text-foreground hover:bg-chrome-border/50 transition-colors"
            title="Close"
          >
            <Minus className="h-[11px] w-[11px]" />
          </button>
        </div>

        <div className="flex-1 overflow-hidden">
          <Suspense
            fallback={
              <div className="h-full flex items-center justify-center">
                <div className="animate-spin rounded-full h-4 w-4 border border-t-transparent border-primary" />
              </div>
            }
          >
            {/* The id its pane writes state back under — the store routes it to
                floatingViewport.state rather than into the layout tree. */}
            <ViewportContent
              type={type}
              id={FLOATING_VIEWPORT_ID}
              state={state}
            />
          </Suspense>
        </div>
      </div>

      {(["n", "s", "e", "w", "ne", "nw", "se", "sw"] as Edge[]).map((edge) => {
        const isCorner = edge.length === 2;
        const sz = isCorner ? "w-3 h-3" : edge === "n" || edge === "s" ? "h-1.5 left-3 right-3" : "w-1.5 top-3 bottom-3";
        const pos =
          edge === "n" ? "top-0 left-0 right-0" :
          edge === "s" ? "bottom-0 left-0 right-0" :
          edge === "e" ? "right-0 top-0 bottom-0" :
          edge === "w" ? "left-0 top-0 bottom-0" :
          edge === "ne" ? "top-0 right-0" :
          edge === "nw" ? "top-0 left-0" :
          edge === "se" ? "bottom-0 right-0" :
          "bottom-0 left-0";

        return (
          <div
            key={edge}
            className={`absolute ${pos} ${sz} ${edgeCursors[edge]}`}
            onPointerDown={(e) => startEdgeResize(e, edge)}
          />
        );
      })}
      <div className="absolute bottom-1 right-1 pointer-events-none text-content-tertiary">
        <GripVertical className="h-[10px] w-[10px] rotate-[-45deg]" />
      </div>
    </div>
  );
}

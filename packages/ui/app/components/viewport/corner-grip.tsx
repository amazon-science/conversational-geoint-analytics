"use client";

import { useCallback, useRef } from "react";
import { useViewportStore } from "@/lib/store";

function findViewportAt(x: number, y: number, sourceId: string): string | null {
  const el = document.elementFromPoint(x, y);
  if (!el) return null;
  let target: HTMLElement | null = el as HTMLElement;
  while (target && !target.dataset.viewportId) {
    target = target.parentElement;
  }
  if (target && target.dataset.viewportId !== sourceId) {
    return target.dataset.viewportId ?? null;
  }
  return null;
}

export function useMergeGripDrag(viewportId: string) {
  const mergeViewport = useViewportStore((s) => s.mergeViewport);
  const layout = useViewportStore((s) => s.layout);
  const dragging = useRef(false);

  const canMerge = layout.type === "split";

  const onPointerDown = useCallback(
    (e: React.PointerEvent) => {
      if (!canMerge) return;
      e.preventDefault();
      e.stopPropagation();
      dragging.current = true;

      const handle = e.currentTarget as HTMLElement;
      handle.setPointerCapture(e.pointerId);

      const onPointerMove = (ev: PointerEvent) => {
        if (!dragging.current) return;

        document
          .querySelectorAll("[data-merge-target]")
          .forEach((el) => el.removeAttribute("data-merge-target"));

        const targetId = findViewportAt(ev.clientX, ev.clientY, viewportId);
        if (targetId) {
          const targetEl = document.querySelector(
            `[data-viewport-id="${targetId}"]`,
          );
          targetEl?.setAttribute("data-merge-target", "true");
        }
      };

      const onPointerUp = (ev: PointerEvent) => {
        dragging.current = false;
        handle.releasePointerCapture(e.pointerId);
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onPointerUp);

        document
          .querySelectorAll("[data-merge-target]")
          .forEach((el) => el.removeAttribute("data-merge-target"));

        const targetId = findViewportAt(ev.clientX, ev.clientY, viewportId);
        if (targetId) {
          mergeViewport(viewportId, targetId);
        }
      };

      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", onPointerUp);
    },
    [viewportId, canMerge, mergeViewport],
  );

  return { onPointerDown, canMerge };
}

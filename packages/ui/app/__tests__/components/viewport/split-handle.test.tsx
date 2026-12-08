/**
 * Contract under test — SplitHandle (components/viewport/split-handle.tsx)
 *
 * Exports: SplitHandle({ direction, onResize })
 *   - Renders a drag handle div carrying data-split-dir=<direction> so other
 *     handles can discover it as a snap line (and so layout-renderer/e2e can
 *     target it).
 *   - direction="horizontal" → the handle resizes along the X axis;
 *     direction="vertical" → along the Y axis.
 *   - On pointerdown it captures the pointer and begins a drag. Every
 *     pointermove reports onResize(ratio) where
 *         ratio = (pointerPos - parentOrigin) / parentSize
 *     measured against the handle's PARENT element rect on the drag axis
 *     (clientX/left/width for horizontal, clientY/top/height for vertical).
 *   - Snapping: if the pointer is within 8px of the CENTER of any OTHER
 *     handle with the same axis (data-split-dir='horizontal' handles are
 *     X-axis lines, 'vertical' are Y-axis lines), the reported ratio is
 *     computed from that line instead of the raw pointer position. The
 *     handle being dragged never snaps to itself, and perpendicular
 *     handles are ignored.
 *   - On pointerup the drag ends: listeners are removed and further
 *     pointermoves report nothing.
 *   - The ratio is NOT clamped here (clamping is the store's job).
 */

import React from "react";
import { render, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { SplitHandle } from "@/components/viewport/split-handle";
import type { SplitDirection } from "@/lib/types/viewport-types";

function makeRect({
  left = 0,
  top = 0,
  width = 0,
  height = 0,
}: Partial<Pick<DOMRect, "left" | "top" | "width" | "height">>): DOMRect {
  return {
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    x: left,
    y: top,
    toJSON: () => ({}),
  } as DOMRect;
}

/** Render a handle whose parent rect is mocked to the given geometry. */
function renderHandle(
  direction: SplitDirection,
  parentRect: DOMRect,
): { handle: HTMLElement; onResize: jest.Mock } {
  const onResize = jest.fn();
  const { container } = render(
    <SplitHandle direction={direction} onResize={onResize} />,
  );
  jest.spyOn(container, "getBoundingClientRect").mockReturnValue(parentRect);
  const handle = container.querySelector<HTMLElement>(
    `[data-split-dir='${direction}']`,
  );
  if (!handle) throw new Error("handle did not render with data-split-dir");
  return { handle, onResize };
}

/** Create a decoy sibling handle in the document with a fixed center. */
function addDecoyHandle(
  dir: SplitDirection,
  rect: DOMRect,
): HTMLElement {
  const decoy = document.createElement("div");
  decoy.setAttribute("data-split-dir", dir);
  jest.spyOn(decoy, "getBoundingClientRect").mockReturnValue(rect);
  document.body.appendChild(decoy);
  return decoy;
}

afterEach(() => {
  jest.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("SplitHandle — horizontal drag", () => {
  const parentRect = makeRect({ left: 100, top: 0, width: 400, height: 300 });

  it("reports ratio relative to the parent rect on pointermove", () => {
    const { handle, onResize } = renderHandle("horizontal", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 300 });
    fireEvent.pointerMove(window, { clientX: 200, clientY: 999 });
    // (200 - 100) / 400
    expect(onResize).toHaveBeenLastCalledWith(0.25);

    fireEvent.pointerMove(window, { clientX: 400 });
    // (400 - 100) / 400
    expect(onResize).toHaveBeenLastCalledWith(0.75);
    expect(onResize).toHaveBeenCalledTimes(2);
  });

  it("does not clamp extreme ratios (clamping is the store's job)", () => {
    const { handle, onResize } = renderHandle("horizontal", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 300 });
    fireEvent.pointerMove(window, { clientX: 40 });
    expect(onResize).toHaveBeenLastCalledWith((40 - 100) / 400); // negative

    fireEvent.pointerMove(window, { clientX: 600 });
    expect(onResize).toHaveBeenLastCalledWith(1.25);
  });

  it("stops reporting after pointerup", () => {
    const { handle, onResize } = renderHandle("horizontal", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 7, clientX: 300 });
    fireEvent.pointerMove(window, { clientX: 200 });
    expect(onResize).toHaveBeenCalledTimes(1);

    fireEvent.pointerUp(window, { pointerId: 7 });
    fireEvent.pointerMove(window, { clientX: 260 });
    fireEvent.pointerMove(window, { clientX: 280 });
    expect(onResize).toHaveBeenCalledTimes(1);
  });

  it("snaps to another horizontal handle's center within 8px", () => {
    // Decoy handle centered at x = 236 + 8/2 = 240.
    addDecoyHandle(
      "horizontal",
      makeRect({ left: 236, top: 0, width: 8, height: 300 }),
    );
    const { handle, onResize } = renderHandle("horizontal", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 300 });

    // 245 is within 8px of the 240 line → snapped ratio (240-100)/400
    fireEvent.pointerMove(window, { clientX: 245 });
    expect(onResize).toHaveBeenLastCalledWith((240 - 100) / 400);

    // 249 is 9px away → no snap, raw ratio
    fireEvent.pointerMove(window, { clientX: 249 });
    expect(onResize).toHaveBeenLastCalledWith((249 - 100) / 400);
  });

  it("ignores vertical handles as snap lines for a horizontal drag", () => {
    // A vertical decoy whose center would be at x=240 if it were counted.
    addDecoyHandle(
      "vertical",
      makeRect({ left: 236, top: 0, width: 8, height: 300 }),
    );
    const { handle, onResize } = renderHandle("horizontal", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 300 });
    fireEvent.pointerMove(window, { clientX: 241 });
    // Raw ratio — no snapping to a perpendicular handle.
    expect(onResize).toHaveBeenLastCalledWith((241 - 100) / 400);
  });

  it("never snaps to itself", () => {
    // The dragged handle is the ONLY horizontal handle in the document.
    // If it wrongly included itself in the snap lines, a move near its own
    // center would distort the ratio; with self-exclusion the raw ratio wins.
    const { handle, onResize } = renderHandle("horizontal", parentRect);
    jest
      .spyOn(handle, "getBoundingClientRect")
      .mockReturnValue(makeRect({ left: 296, top: 0, width: 8, height: 300 }));

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 300 });
    fireEvent.pointerMove(window, { clientX: 303 });
    expect(onResize).toHaveBeenLastCalledWith((303 - 100) / 400);
  });
});

describe("SplitHandle — vertical drag", () => {
  const parentRect = makeRect({ left: 0, top: 50, width: 300, height: 200 });

  it("reports ratio from clientY against the parent's top/height", () => {
    const { handle, onResize } = renderHandle("vertical", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 2, clientY: 150 });
    fireEvent.pointerMove(window, { clientX: 999, clientY: 150 });
    // (150 - 50) / 200
    expect(onResize).toHaveBeenLastCalledWith(0.5);

    fireEvent.pointerMove(window, { clientY: 90 });
    expect(onResize).toHaveBeenLastCalledWith(0.2);
  });

  it("snaps to another vertical handle's center on the Y axis", () => {
    // Decoy vertical handle centered at y = 116 + 8/2 = 120.
    addDecoyHandle(
      "vertical",
      makeRect({ left: 0, top: 116, width: 300, height: 8 }),
    );
    const { handle, onResize } = renderHandle("vertical", parentRect);

    fireEvent.pointerDown(handle, { pointerId: 2, clientY: 150 });
    fireEvent.pointerMove(window, { clientY: 125 });
    expect(onResize).toHaveBeenLastCalledWith((120 - 50) / 200);
  });
});

/**
 * Contract under test — useMergeGripDrag (components/viewport/corner-grip.tsx)
 *
 * Exports: useMergeGripDrag(viewportId) → { onPointerDown, canMerge }
 *   - canMerge is true only while the store layout root is a split;
 *     with a single-viewport layout there is nothing to merge into and
 *     onPointerDown must be inert (no drag, no highlights, no merge).
 *   - Once a drag starts (pointerdown on the grip):
 *       * every pointermove hit-tests document.elementFromPoint(clientX,
 *         clientY), walks UP from that element to the nearest ancestor
 *         carrying data-viewport-id, and — if that viewport is NOT the
 *         source viewport — marks exactly that element with
 *         data-merge-target="true", clearing any previous marks;
 *       * hovering over the source viewport itself, or over nothing,
 *         leaves no element marked.
 *   - On pointerup:
 *       * all data-merge-target marks are removed;
 *       * if the drop point resolves to a different viewport, the store's
 *         mergeViewport(sourceId, targetId) runs — observable as the
 *         source pane leaving the layout tree and the target becoming the
 *         active viewport;
 *       * dropping over the source (or nowhere) leaves the layout intact;
 *       * the drag ends: later pointermoves no longer mark targets.
 *
 * Uses the REAL viewport store (zustand) — merge results are asserted on
 * store state. document.elementFromPoint is a browser API jsdom lacks, so
 * it is stubbed per test.
 */

import React from "react";
import { render, fireEvent, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import { useMergeGripDrag } from "@/components/viewport/corner-grip";
import { useViewportStore } from "@/lib/store";
import type { LayoutNode } from "@/lib/types/viewport-types";

function Grip({ viewportId }: { viewportId: string }) {
  const { onPointerDown, canMerge } = useMergeGripDrag(viewportId);
  return (
    <button
      data-testid="grip"
      data-can-merge={String(canMerge)}
      onPointerDown={onPointerDown}
    >
      grip
    </button>
  );
}

const SPLIT_LAYOUT: LayoutNode = {
  type: "split",
  id: "root",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    { type: "viewport", id: "vp-a", viewport: "chat" },
    { type: "viewport", id: "vp-b", viewport: "map" },
  ],
};

const SINGLE_LAYOUT: LayoutNode = {
  type: "viewport",
  id: "vp-solo",
  viewport: "chat",
};

let elementFromPoint: jest.Mock;

/** Render the grip for `sourceId` plus plain viewport panes in the DOM. */
function setup(sourceId: string, layout: LayoutNode) {
  useViewportStore.setState({ layout, activeViewportId: null });
  render(
    <div>
      <div data-viewport-id="vp-a" data-testid="pane-a">
        <span data-testid="inner-a">inside A</span>
      </div>
      <div data-viewport-id="vp-b" data-testid="pane-b">
        <span data-testid="inner-b">inside B</span>
      </div>
      <Grip viewportId={sourceId} />
    </div>,
  );
  return {
    grip: screen.getByTestId("grip"),
    paneA: screen.getByTestId("pane-a"),
    paneB: screen.getByTestId("pane-b"),
  };
}

beforeEach(() => {
  elementFromPoint = jest.fn().mockReturnValue(null);
  Object.defineProperty(document, "elementFromPoint", {
    value: elementFromPoint,
    writable: true,
    configurable: true,
  });
});

afterEach(() => {
  useViewportStore.setState({
    layout: SINGLE_LAYOUT,
    activeViewportId: null,
  });
});

describe("useMergeGripDrag — canMerge gating", () => {
  it("reports canMerge=false for a single-viewport layout and ignores drags", () => {
    const { grip, paneB } = setup("vp-solo", SINGLE_LAYOUT);
    expect(grip).toHaveAttribute("data-can-merge", "false");

    elementFromPoint.mockReturnValue(paneB);
    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 5, clientY: 5 });
    fireEvent.pointerMove(window, { clientX: 50, clientY: 50 });
    expect(paneB).not.toHaveAttribute("data-merge-target");

    fireEvent.pointerUp(window, { clientX: 50, clientY: 50 });
    expect(useViewportStore.getState().layout).toEqual(SINGLE_LAYOUT);
  });

  it("reports canMerge=true when the layout root is a split", () => {
    const { grip } = setup("vp-a", SPLIT_LAYOUT);
    expect(grip).toHaveAttribute("data-can-merge", "true");
  });
});

describe("useMergeGripDrag — hover highlighting", () => {
  it("marks the hovered sibling viewport and clears the mark when leaving", () => {
    const { grip, paneB } = setup("vp-a", SPLIT_LAYOUT);

    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });

    elementFromPoint.mockReturnValue(paneB);
    fireEvent.pointerMove(window, { clientX: 10, clientY: 10 });
    expect(paneB).toHaveAttribute("data-merge-target", "true");

    // Move off any viewport → previous highlight is cleared.
    elementFromPoint.mockReturnValue(null);
    fireEvent.pointerMove(window, { clientX: 20, clientY: 20 });
    expect(paneB).not.toHaveAttribute("data-merge-target");
  });

  it("resolves a nested descendant to its viewport ancestor", () => {
    const { grip, paneB } = setup("vp-a", SPLIT_LAYOUT);
    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });

    elementFromPoint.mockReturnValue(screen.getByTestId("inner-b"));
    fireEvent.pointerMove(window, { clientX: 10, clientY: 10 });
    expect(paneB).toHaveAttribute("data-merge-target", "true");
  });

  it("never highlights the source viewport itself", () => {
    const { grip, paneA } = setup("vp-a", SPLIT_LAYOUT);
    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });

    elementFromPoint.mockReturnValue(screen.getByTestId("inner-a"));
    fireEvent.pointerMove(window, { clientX: 10, clientY: 10 });
    expect(paneA).not.toHaveAttribute("data-merge-target");
  });
});

describe("useMergeGripDrag — drop behavior", () => {
  it("merges into the viewport under the drop point and clears highlights", () => {
    const { grip, paneB } = setup("vp-a", SPLIT_LAYOUT);

    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });
    elementFromPoint.mockReturnValue(paneB);
    fireEvent.pointerMove(window, { clientX: 10, clientY: 10 });
    fireEvent.pointerUp(window, { clientX: 10, clientY: 10 });

    const state = useViewportStore.getState();
    // Source pane vp-a is gone; the split collapsed to the target viewport.
    expect(state.layout).toEqual({
      type: "viewport",
      id: "vp-b",
      viewport: "map",
    });
    expect(state.activeViewportId).toBe("vp-b");
    expect(paneB).not.toHaveAttribute("data-merge-target");
  });

  it("does not merge when dropped over the source viewport", () => {
    const { grip } = setup("vp-a", SPLIT_LAYOUT);

    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });
    elementFromPoint.mockReturnValue(screen.getByTestId("pane-a"));
    fireEvent.pointerUp(window, { clientX: 10, clientY: 10 });

    expect(useViewportStore.getState().layout).toEqual(SPLIT_LAYOUT);
  });

  it("does not merge when dropped over empty space", () => {
    const { grip } = setup("vp-a", SPLIT_LAYOUT);

    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });
    elementFromPoint.mockReturnValue(null);
    fireEvent.pointerUp(window, { clientX: 10, clientY: 10 });

    expect(useViewportStore.getState().layout).toEqual(SPLIT_LAYOUT);
  });

  it("stops tracking after the drop — later moves mark nothing", () => {
    const { grip, paneB } = setup("vp-a", SPLIT_LAYOUT);

    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });
    elementFromPoint.mockReturnValue(null);
    fireEvent.pointerUp(window, { clientX: 10, clientY: 10 });

    elementFromPoint.mockReturnValue(paneB);
    fireEvent.pointerMove(window, { clientX: 10, clientY: 10 });
    expect(paneB).not.toHaveAttribute("data-merge-target");
  });
});

/**
 * Contract for FloatingViewport (components/viewport/floating-viewport.tsx)
 *
 * A draggable, resizable floating window that hosts a single viewport.
 * Props: FloatingViewportState = { type: ViewportType, state?: Record<string, unknown> }.
 *
 * Observable contract:
 * - Renders a fixed-position container (data-floating-viewport) at initial
 *   position (80, 80) with initial size 507x400.
 * - Title bar shows the human label from VIEWPORT_LABELS[type]; if the type
 *   has no label entry, the raw type string is shown.
 * - The viewport body is rendered via ViewportContent with id="floating",
 *   forwarding the `type` and `state` props. That id must be one the viewport
 *   store resolves: the pane writes its own state back under it, so anything
 *   it records (a chat's conversation) has to be readable afterwards.
 * - Close button ("Close") clears the floating viewport in the viewport
 *   store (floatingViewport becomes null). Pressing pointer down on the
 *   close button must NOT start a drag.
 * - Dragging: pointerdown on the title bar records the grab offset; while
 *   dragging, pointermove repositions the window (pointer minus offset);
 *   pointerup ends the drag (subsequent moves do nothing). Moves without a
 *   preceding pointerdown do nothing.
 * - Resizing: 8 edge/corner handles. Dragging a handle resizes from that
 *   edge; east/south grow width/height with the pointer, west/north grow
 *   toward the pointer while shifting position so the opposite edge stays
 *   fixed. Width clamps at 280, height at 180 (position shift is clamped
 *   accordingly). Releasing the pointer detaches the window listeners so
 *   further moves do nothing.
 */
import React from "react";
import { act, render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

/** The id the real pane is handed — captured so a test can write state as it does. */
let lastContentId: string | null = null;

// ViewportContent is the plugin/dynamic-import loader boundary — it lazily
// imports entire viewport apps (map, chat, ...). Stub it with a visible
// element so prop forwarding is asserted through rendered output.
jest.mock("@/components/viewport/viewport-registry", () => ({
  ViewportContent: ({
    type,
    id,
    state,
  }: {
    type: string;
    id: string;
    state?: Record<string, unknown>;
  }) => {
    lastContentId = id;
    return (
      <div data-testid="viewport-content">
        {`type=${type};id=${id};state=${JSON.stringify(state ?? null)}`}
      </div>
    );
  },
}));

// The shared lucide-react manual mock enumerates icons explicitly and is
// missing GripVertical (used only by this component). Extend the shared
// mock rather than re-mocking lucide-react wholesale.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const React = jest.requireActual("react");
  return {
    ...actual,
    GripVertical:
      actual.GripVertical ??
      ((props: Record<string, unknown>) =>
        React.createElement("svg", {
          "data-testid": "lucide-gripvertical",
          ...props,
        })),
  };
});

import { FloatingViewport } from "@/components/viewport/floating-viewport";
import { useViewportStore } from "@/lib/store";
import { openChatId } from "@/lib/store/open-chat";
import type { ViewportType } from "@/lib/types/viewport-types";

function renderFloating(type: ViewportType = "capabilities", state?: Record<string, unknown>) {
  const utils = render(<FloatingViewport type={type} state={state} />);
  const root = utils.container.querySelector(
    "[data-floating-viewport]",
  ) as HTMLElement;
  // Root children: [card, n, s, e, w, ne, nw, se, sw, grip]
  const edgeEls = Array.from(root.children).slice(1, 9) as HTMLElement[];
  const edges = {
    n: edgeEls[0],
    s: edgeEls[1],
    e: edgeEls[2],
    w: edgeEls[3],
    ne: edgeEls[4],
    nw: edgeEls[5],
    se: edgeEls[6],
    sw: edgeEls[7],
  };
  return { ...utils, root, edges };
}

function titleBar(labelText: string): HTMLElement {
  return screen.getByText(labelText).parentElement as HTMLElement;
}

function windowPointerMove(clientX: number, clientY: number) {
  fireEvent(
    window,
    new PointerEvent("pointermove", { clientX, clientY }),
  );
}

function windowPointerUp() {
  fireEvent(window, new PointerEvent("pointerup"));
}

describe("FloatingViewport", () => {
  describe("rendering", () => {
    it("renders at the initial position and size", () => {
      const { root } = renderFloating();
      expect(root).toHaveStyle({
        left: "80px",
        top: "80px",
        width: "507px",
        height: "400px",
      });
    });

    it("shows the mapped label for a known viewport type", () => {
      renderFloating("capabilities");
      expect(screen.getByText("Capabilities")).toBeInTheDocument();
    });

    it("falls back to the raw type string when no label exists", () => {
      renderFloating("mystery-pane" as ViewportType);
      expect(screen.getByText("mystery-pane")).toBeInTheDocument();
    });

    it("renders the viewport content with id 'floating', forwarding type and state", () => {
      renderFloating("timeline", { datasetId: "ds-42" });
      expect(screen.getByTestId("viewport-content")).toHaveTextContent(
        'type=timeline;id=floating;state={"datasetId":"ds-42"}',
      );
    });

    it("renders content without state when none is given", () => {
      renderFloating("capabilities");
      expect(screen.getByTestId("viewport-content")).toHaveTextContent(
        "type=capabilities;id=floating;state=null",
      );
    });
  });

  describe("the state its pane writes back", () => {
    it("is reachable under the id the pane is handed", () => {
      // The pane is NOT a node in the layout tree, so this id used to resolve
      // nowhere: every setViewportState from a popped-out pane was dropped, and
      // a popped-out chat's conversation went unrecorded — artifacts stamped
      // untagged while that chat streamed.
      useViewportStore.getState().popOutViewport("chat");
      renderFloating("chat");

      // Exactly what ChatViewport does on selecting a conversation
      // (components/viewports/chat-viewport.tsx), with the id it is given.
      act(() => {
        useViewportStore
          .getState()
          .setViewportState(lastContentId!, { chatId: "chat-floating" });
      });

      expect(useViewportStore.getState().floatingViewport?.state).toEqual({
        chatId: "chat-floating",
      });
      // ...and the resolver every artifact tag reads now finds it.
      expect(openChatId()).toBe("chat-floating");
    });

    it("reaches the rendered pane, so the id cannot freeze at pop-out time", () => {
      useViewportStore.getState().popOutViewport("chat", { chatId: "chat-a" });
      const view = render(
        <FloatingViewport type="chat" state={{ chatId: "chat-a" }} />,
      );
      act(() => {
        useViewportStore
          .getState()
          .setViewportState(lastContentId!, { chatId: "chat-b" });
      });
      // The layouts re-render the pane from the store (app/**/layout.tsx), so
      // re-render with what the store now holds and the pane shows it.
      const floating = useViewportStore.getState().floatingViewport!;
      view.rerender(
        <FloatingViewport type={floating.type} state={floating.state} />,
      );
      expect(screen.getByTestId("viewport-content")).toHaveTextContent(
        'state={"chatId":"chat-b"}',
      );
    });
  });

  describe("close button", () => {
    it("clears the floating viewport in the store when clicked", () => {
      useViewportStore.setState({
        floatingViewport: { type: "capabilities" },
      });
      renderFloating("capabilities");
      fireEvent.click(screen.getByTitle("Close"));
      expect(useViewportStore.getState().floatingViewport).toBeNull();
    });

    it("does not start a drag when pointer goes down on the close button", () => {
      const { root } = renderFloating("capabilities");
      const bar = titleBar("Capabilities");
      // Pointer down on the button (stopPropagation should keep the header
      // from entering drag mode), then move over the header.
      fireEvent.pointerDown(screen.getByTitle("Close"), {
        clientX: 100,
        clientY: 90,
        pointerId: 1,
      });
      fireEvent.pointerMove(bar, { clientX: 300, clientY: 300 });
      expect(root).toHaveStyle({ left: "80px", top: "80px" });
    });
  });

  describe("dragging via the title bar", () => {
    it("moves the window by the pointer delta, preserving the grab offset", () => {
      const { root } = renderFloating("capabilities");
      const bar = titleBar("Capabilities");
      // Grab at (100, 90): offset from window origin (80, 80) is (20, 10).
      fireEvent.pointerDown(bar, { clientX: 100, clientY: 90, pointerId: 1 });
      fireEvent.pointerMove(bar, { clientX: 150, clientY: 140 });
      expect(root).toHaveStyle({ left: "130px", top: "130px" });
      // Continue the drag — position follows the pointer.
      fireEvent.pointerMove(bar, { clientX: 60, clientY: 200 });
      expect(root).toHaveStyle({ left: "40px", top: "190px" });
    });

    it("ignores pointer moves when no drag is in progress", () => {
      const { root } = renderFloating("capabilities");
      const bar = titleBar("Capabilities");
      fireEvent.pointerMove(bar, { clientX: 500, clientY: 500 });
      expect(root).toHaveStyle({ left: "80px", top: "80px" });
    });

    it("stops moving after pointer up", () => {
      const { root } = renderFloating("capabilities");
      const bar = titleBar("Capabilities");
      fireEvent.pointerDown(bar, { clientX: 100, clientY: 90, pointerId: 1 });
      fireEvent.pointerMove(bar, { clientX: 150, clientY: 140 });
      fireEvent.pointerUp(bar);
      fireEvent.pointerMove(bar, { clientX: 400, clientY: 400 });
      expect(root).toHaveStyle({ left: "130px", top: "130px" });
    });
  });

  describe("resizing via edge handles", () => {
    it("south-east corner grows width and height without moving the window", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.se, { clientX: 200, clientY: 200, pointerId: 2 });
      windowPointerMove(250, 260);
      expect(root).toHaveStyle({
        width: "557px",
        height: "460px",
        left: "80px",
        top: "80px",
      });
      windowPointerUp();
    });

    it("north-west corner resizes while keeping the south-east edge fixed", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.nw, { clientX: 200, clientY: 200, pointerId: 3 });
      // Drag toward SE by (30, 40): width 507->477, height 400->360,
      // position shifts so right/bottom edges stay put.
      windowPointerMove(230, 240);
      expect(root).toHaveStyle({
        width: "477px",
        height: "360px",
        left: "110px",
        top: "120px",
      });
      windowPointerUp();
    });

    it("clamps width at the 280px minimum on a west drag", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.w, { clientX: 200, clientY: 200, pointerId: 4 });
      windowPointerMove(200 + 5000, 200);
      // Width clamps to 280; x shifts by exactly (507 - 280) = 227.
      expect(root).toHaveStyle({
        width: "280px",
        height: "400px",
        left: "307px",
        top: "80px",
      });
      windowPointerUp();
    });

    it("clamps height at the 180px minimum on a north drag", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.n, { clientX: 200, clientY: 200, pointerId: 5 });
      windowPointerMove(200, 200 + 5000);
      // Height clamps to 180; y shifts by exactly (400 - 180) = 220.
      expect(root).toHaveStyle({
        width: "507px",
        height: "180px",
        left: "80px",
        top: "300px",
      });
      windowPointerUp();
    });

    it("east handle only changes width; south handle only changes height", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.e, { clientX: 0, clientY: 0, pointerId: 6 });
      windowPointerMove(93, 999); // dy must be ignored for "e"
      expect(root).toHaveStyle({ width: "600px", height: "400px" });
      windowPointerUp();

      fireEvent.pointerDown(edges.s, { clientX: 0, clientY: 0, pointerId: 7 });
      windowPointerMove(999, 100); // dx must be ignored for "s"
      expect(root).toHaveStyle({ width: "600px", height: "500px" });
      windowPointerUp();
    });

    it("stops resizing after pointer up", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.se, { clientX: 200, clientY: 200, pointerId: 8 });
      windowPointerMove(250, 250);
      windowPointerUp();
      windowPointerMove(900, 900);
      expect(root).toHaveStyle({ width: "557px", height: "450px" });
    });

    it("resizing an edge does not trigger a title-bar drag", () => {
      const { root, edges } = renderFloating("capabilities");
      fireEvent.pointerDown(edges.se, { clientX: 200, clientY: 200, pointerId: 9 });
      windowPointerMove(260, 270);
      // A pure SE resize leaves the origin untouched.
      expect(root).toHaveStyle({ left: "80px", top: "80px" });
      windowPointerUp();
    });
  });
});

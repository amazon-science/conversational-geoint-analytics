/**
 * Contract under test — LayoutRenderer (components/viewport/layout-renderer.tsx)
 *
 * Exports: LayoutRenderer({ node }) — recursively renders a LayoutNode tree.
 *   - node.type === "viewport": renders that viewport as a pane (ViewportShell)
 *     carrying data-viewport-id=<node.id> / data-viewport-type=<node.viewport>
 *     and showing the viewport's content and label.
 *   - node.type === "split": renders BOTH children (recursively — nested
 *     splits render all leaf viewports) separated by a SplitHandle whose
 *     data-split-dir matches the split's direction.
 *       * horizontal split → children laid out left/right, first child sized
 *         width = ratio*100%, second width = (1-ratio)*100%.
 *       * vertical split → children stacked, sized by height instead.
 *   - On narrow screens (STACKED_LAYOUT_QUERY) the tree is flattened into one
 *     vertically scrolling column of panes in reading order, no split handles.
 *   - Dragging the split handle resizes THIS split in the viewport store:
 *     resizeSplit(node.id, ratio) — observable as the store layout's ratio
 *     for that split node changing (clamped to [0.1, 0.9] by the store).
 *
 * Real viewport store and real ViewportShell/SplitHandle are used. Viewport
 * content components are injected through the PluginRegistryContext provider
 * (the registry is the designed extension boundary). The auth hook (network
 * session boundary) is mocked.
 */

import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

// The shared __mocks__/lucide-react.js lacks several icons ViewportShell
// uses (Columns2, Rows2, GripVertical, Maximize2, Minimize2), which makes
// rendering crash with "Element type is invalid". Supplement it with a
// Proxy that serves any icon name.
jest.mock("lucide-react", () => {
  const ReactLib = jest.requireActual("react");
  const cache = new Map<string, unknown>();
  return new Proxy(
    {},
    {
      get(_target, prop: string) {
        if (prop === "__esModule") return true;
        if (!cache.has(prop)) {
          const Icon = (props: Record<string, unknown>) =>
            ReactLib.createElement("svg", {
              "data-testid": `lucide-${prop.toLowerCase()}`,
              ...props,
            });
          Icon.displayName = `Lucide${prop}`;
          cache.set(prop, Icon);
        }
        return cache.get(prop);
      },
    },
  );
});

jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: {
      id: "u1",
      name: "Test User",
      email: "test@example.com",
      role: "user",
      groups: [],
    },
    isLoading: false,
  }),
}));

import {
  LayoutRenderer,
  STACKED_LAYOUT_QUERY,
} from "@/components/viewport/layout-renderer";
import { useViewportStore } from "@/lib/store";
import type { LayoutNode } from "@/lib/types/viewport-types";
import { PluginRegistryContext } from "@fangorn/plugins";

// --- Test viewport components injected via the plugin registry ------------

function ChatStub(props: { id: string }) {
  return <div data-testid={`content-chat-${props.id}`}>chat content</div>;
}
function MapStub(props: { id: string }) {
  return <div data-testid={`content-map-${props.id}`}>map content</div>;
}

const viewportTypes = new Map([
  ["chat", { type: "chat", label: "Chat", component: ChatStub }],
  ["map", { type: "map", label: "Map", component: MapStub }],
]);

const fakeRegistry = {
  subscribe: () => () => {},
  getViewportTypes: () => viewportTypes,
} as unknown as React.ContextType<typeof PluginRegistryContext>;

function renderLayout(node: LayoutNode) {
  useViewportStore.setState({ layout: node, activeViewportId: null });
  return render(
    <PluginRegistryContext.Provider value={fakeRegistry}>
      <LayoutRenderer node={node} />
    </PluginRegistryContext.Provider>,
  );
}

const LEAF: LayoutNode = { type: "viewport", id: "vp-1", viewport: "chat" };

function split(
  id: string,
  direction: "horizontal" | "vertical",
  ratio: number,
  children: [LayoutNode, LayoutNode],
): LayoutNode {
  return { type: "split", id, direction, ratio, children };
}

afterEach(() => {
  useViewportStore.setState({
    layout: { type: "viewport", id: "default", viewport: "chat" },
    activeViewportId: null,
  });
});

describe("LayoutRenderer — leaf viewport nodes", () => {
  it("renders a viewport pane with its id, type, content, and label", () => {
    const { container } = renderLayout(LEAF);

    const pane = container.querySelector('[data-viewport-id="vp-1"]');
    expect(pane).not.toBeNull();
    expect(pane).toHaveAttribute("data-viewport-type", "chat");
    expect(screen.getByTestId("content-chat-vp-1")).toHaveTextContent(
      "chat content",
    );
    expect(screen.getByText("Chat")).toBeInTheDocument();
    // A lone viewport has no split handle.
    expect(container.querySelector("[data-split-dir]")).toBeNull();
  });
});

describe("LayoutRenderer — split nodes", () => {
  it("renders both children of a horizontal split with ratio-derived widths", () => {
    const node = split("s1", "horizontal", 0.3, [
      { type: "viewport", id: "vp-a", viewport: "chat" },
      { type: "viewport", id: "vp-b", viewport: "map" },
    ]);
    const { container } = renderLayout(node);

    expect(screen.getByTestId("content-chat-vp-a")).toBeInTheDocument();
    expect(screen.getByTestId("content-map-vp-b")).toBeInTheDocument();

    const handle = container.querySelector("[data-split-dir]");
    expect(handle).toHaveAttribute("data-split-dir", "horizontal");

    const root = container.firstElementChild as HTMLElement;
    const firstPane = root.children[0] as HTMLElement;
    const secondPane = root.children[2] as HTMLElement;
    expect(firstPane.style.width).toBe("30%");
    expect(firstPane.style.height).toBe("");
    expect(secondPane.style.width).toBe("70%");
    // The handle sits between the two panes.
    expect(root.children[1]).toBe(handle);
  });

  it("sizes a vertical split by height and tags the handle vertical", () => {
    const node = split("s1", "vertical", 0.25, [
      { type: "viewport", id: "vp-a", viewport: "chat" },
      { type: "viewport", id: "vp-b", viewport: "map" },
    ]);
    const { container } = renderLayout(node);

    expect(
      container.querySelector("[data-split-dir]"),
    ).toHaveAttribute("data-split-dir", "vertical");

    const root = container.firstElementChild as HTMLElement;
    const firstPane = root.children[0] as HTMLElement;
    const secondPane = root.children[2] as HTMLElement;
    expect(firstPane.style.height).toBe("25%");
    expect(firstPane.style.width).toBe("");
    expect(secondPane.style.height).toBe("75%");
  });

  it("recursively renders nested splits down to every leaf viewport", () => {
    const node = split("outer", "horizontal", 0.5, [
      { type: "viewport", id: "vp-a", viewport: "chat" },
      split("inner", "vertical", 0.6, [
        { type: "viewport", id: "vp-b", viewport: "map" },
        { type: "viewport", id: "vp-c", viewport: "chat" },
      ]),
    ]);
    const { container } = renderLayout(node);

    expect(screen.getByTestId("content-chat-vp-a")).toBeInTheDocument();
    expect(screen.getByTestId("content-map-vp-b")).toBeInTheDocument();
    expect(screen.getByTestId("content-chat-vp-c")).toBeInTheDocument();

    const handles = container.querySelectorAll("[data-split-dir]");
    expect(handles).toHaveLength(2);
    expect(handles[0]).toHaveAttribute("data-split-dir", "horizontal");
    expect(handles[1]).toHaveAttribute("data-split-dir", "vertical");
  });
});

describe("LayoutRenderer — resize wiring", () => {
  function dragHandle(
    container: HTMLElement,
    dir: string,
    moveTo: { clientX?: number; clientY?: number },
  ) {
    const handle = container.querySelector<HTMLElement>(
      `[data-split-dir='${dir}']`,
    )!;
    const flexParent = handle.parentElement as HTMLElement;
    jest.spyOn(flexParent, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 1000,
      height: 500,
      right: 1000,
      bottom: 500,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);

    fireEvent.pointerDown(handle, { pointerId: 1, clientX: 0, clientY: 0 });
    fireEvent.pointerMove(window, moveTo);
    fireEvent.pointerUp(window, moveTo);
  }

  it("dragging a horizontal handle updates that split's ratio in the store", () => {
    const node = split("s1", "horizontal", 0.5, [
      { type: "viewport", id: "vp-a", viewport: "chat" },
      { type: "viewport", id: "vp-b", viewport: "map" },
    ]);
    const { container } = renderLayout(node);

    dragHandle(container, "horizontal", { clientX: 300, clientY: 0 });

    const layout = useViewportStore.getState().layout;
    expect(layout.type).toBe("split");
    if (layout.type === "split") {
      expect(layout.ratio).toBeCloseTo(0.3);
    }
  });

  it("targets the INNER split when its handle is dragged, and clamps to 0.9", () => {
    const node = split("outer", "horizontal", 0.5, [
      { type: "viewport", id: "vp-a", viewport: "chat" },
      split("inner", "vertical", 0.6, [
        { type: "viewport", id: "vp-b", viewport: "map" },
        { type: "viewport", id: "vp-c", viewport: "chat" },
      ]),
    ]);
    const { container } = renderLayout(node);

    // Drag the vertical (inner) handle to the very bottom → clamped 0.9.
    dragHandle(container, "vertical", { clientX: 0, clientY: 499 });

    const layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("outer split lost");
    expect(layout.ratio).toBe(0.5); // outer untouched
    const inner = layout.children[1];
    if (inner.type !== "split") throw new Error("inner split lost");
    expect(inner.ratio).toBe(0.9);
  });
});

describe("LayoutRenderer — narrow screens (WCAG 1.4.10 reflow)", () => {
  const originalMatchMedia = window.matchMedia;

  function mockNarrow(narrow: boolean) {
    window.matchMedia = jest.fn().mockImplementation((query: string) => ({
      matches: narrow && query === STACKED_LAYOUT_QUERY,
      media: query,
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
    })) as unknown as typeof window.matchMedia;
  }

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
  });

  const NESTED = split("s1", "horizontal", 0.5, [
    { type: "viewport", id: "vp-a", viewport: "chat" },
    split("s2", "vertical", 0.5, [
      { type: "viewport", id: "vp-b", viewport: "map" },
      { type: "viewport", id: "vp-c", viewport: "chat" },
    ]),
  ]);

  it("stacks every pane in reading order with no split handles", () => {
    mockNarrow(true);
    const { container } = renderLayout(NESTED);

    const stack = screen.getByTestId("stacked-layout");
    const ids = Array.from(
      stack.querySelectorAll("[data-viewport-id]"),
    ).map((el) => el.getAttribute("data-viewport-id"));
    expect(ids).toEqual(["vp-a", "vp-b", "vp-c"]);
    expect(container.querySelector("[data-split-dir]")).toBeNull();
  });

  it("scrolls vertically and never horizontally", () => {
    mockNarrow(true);
    renderLayout(NESTED);

    const stack = screen.getByTestId("stacked-layout");
    expect(stack).toHaveClass("overflow-y-auto", "overflow-x-hidden");
  });

  it("keeps the split layout on wide screens", () => {
    mockNarrow(false);
    const { container } = renderLayout(NESTED);

    expect(screen.queryByTestId("stacked-layout")).toBeNull();
    expect(container.querySelectorAll("[data-split-dir]")).toHaveLength(2);
  });
});

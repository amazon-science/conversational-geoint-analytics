/**
 * Contract for app/workspace/[workspaceId]/page.tsx (WorkspacePage):
 *
 * - Wires the route's workspaceId into useWorkspacePersistence so the
 *   persisted layout for that workspace is loaded/saved.
 * - Until the viewport store reports layoutHydrated, it renders ONLY a
 *   pulsing skeleton — neither the layout renderer nor any viewport may
 *   mount, so the provisional default layout cannot leak or be mutated.
 * - Once hydrated with no maximized viewport, it renders the full layout
 *   tree via LayoutRenderer with the store's layout node.
 * - When maximizedViewportId points at a viewport node in the layout, only
 *   that viewport is rendered (ViewportShell with the node's id, viewport
 *   type, and state) instead of the whole layout.
 * - When maximizedViewportId is stale (no matching node) or matches a split
 *   node, it falls back to rendering the full layout.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import type { LayoutNode } from "@fangorn/core";

// --- Boundary mocks --------------------------------------------------------

let mockWorkspaceId = "ws-1";
jest.mock("next/navigation", () => ({
  useParams: () => ({ workspaceId: mockWorkspaceId }),
}));

// Persistence hook opens network/storage side effects — mock the boundary
// and capture what the page passes it.
const mockUsePersistence = jest.fn();
jest.mock("@/hooks/use-workspace-persistence", () => ({
  useWorkspacePersistence: (id: string | null) => mockUsePersistence(id),
}));

// Heavy child components (own layer) — replace with prop-revealing markers.
jest.mock("@/components/viewport/layout-renderer", () => ({
  LayoutRenderer: ({ node }: { node: { id: string } }) => (
    <div data-testid="layout-renderer" data-node-id={node.id} />
  ),
}));
jest.mock("@/components/viewport/viewport-shell", () => ({
  ViewportShell: ({
    id,
    type,
    state,
  }: {
    id: string;
    type: string;
    state?: Record<string, unknown>;
  }) => (
    <div
      data-testid="viewport-shell"
      data-id={id}
      data-type={type}
      data-state={JSON.stringify(state ?? null)}
    />
  ),
}));

// Import after mocks — the real viewport store drives the page.
import WorkspacePage from "@/app/workspace/[workspaceId]/page";
import { useViewportStore } from "@/lib/store";

// --- Fixtures ---------------------------------------------------------------

const chatNode: LayoutNode = {
  type: "viewport",
  id: "vp-chat",
  viewport: "chat",
  state: { chatId: "c-1" },
};

const mapNode: LayoutNode = {
  type: "viewport",
  id: "vp-map",
  viewport: "map",
};

const splitLayout: LayoutNode = {
  type: "split",
  id: "split-root",
  direction: "horizontal",
  ratio: 0.5,
  children: [chatNode, mapNode],
};

describe("WorkspacePage", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockWorkspaceId = "ws-1";
    useViewportStore.setState({
      layout: splitLayout,
      layoutHydrated: true,
      maximizedViewportId: null,
    });
  });

  it("passes the route workspaceId to the persistence hook", () => {
    mockWorkspaceId = "ws-route-7";

    render(<WorkspacePage />);

    expect(mockUsePersistence).toHaveBeenCalledWith("ws-route-7");
    // ...and still renders the layout (sanity that the hook wiring is not
    // the only behavior)
    expect(screen.getByTestId("layout-renderer")).toBeInTheDocument();
  });

  it("renders only a skeleton before the layout hydrates", () => {
    useViewportStore.setState({ layoutHydrated: false });

    const { container } = render(<WorkspacePage />);

    expect(screen.queryByTestId("layout-renderer")).not.toBeInTheDocument();
    expect(screen.queryByTestId("viewport-shell")).not.toBeInTheDocument();
    // Skeleton is present (a pulsing placeholder block)
    expect(container.querySelector(".animate-pulse")).not.toBeNull();
    // Persistence must still be wired so hydration can complete
    expect(mockUsePersistence).toHaveBeenCalledWith("ws-1");
  });

  it("shows the skeleton pre-hydration even when a maximized id is set", () => {
    useViewportStore.setState({
      layoutHydrated: false,
      maximizedViewportId: "vp-chat",
    });

    render(<WorkspacePage />);

    expect(screen.queryByTestId("viewport-shell")).not.toBeInTheDocument();
    expect(screen.queryByTestId("layout-renderer")).not.toBeInTheDocument();
  });

  it("renders the full layout tree once hydrated", () => {
    render(<WorkspacePage />);

    const renderer = screen.getByTestId("layout-renderer");
    expect(renderer).toHaveAttribute("data-node-id", "split-root");
    expect(screen.queryByTestId("viewport-shell")).not.toBeInTheDocument();
  });

  it("renders only the maximized viewport when one is set", () => {
    useViewportStore.setState({ maximizedViewportId: "vp-chat" });

    render(<WorkspacePage />);

    const shell = screen.getByTestId("viewport-shell");
    expect(shell).toHaveAttribute("data-id", "vp-chat");
    expect(shell).toHaveAttribute("data-type", "chat");
    expect(shell).toHaveAttribute(
      "data-state",
      JSON.stringify({ chatId: "c-1" }),
    );
    expect(screen.queryByTestId("layout-renderer")).not.toBeInTheDocument();
  });

  it("maximizes a nested viewport found deep in the tree", () => {
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "outer",
        direction: "vertical",
        ratio: 0.3,
        children: [
          chatNode,
          {
            type: "split",
            id: "inner",
            direction: "horizontal",
            ratio: 0.6,
            children: [
              mapNode,
              { type: "viewport", id: "vp-timeline", viewport: "timeline" },
            ],
          },
        ],
      },
      maximizedViewportId: "vp-timeline",
    });

    render(<WorkspacePage />);

    expect(screen.getByTestId("viewport-shell")).toHaveAttribute(
      "data-id",
      "vp-timeline",
    );
  });

  it("falls back to the full layout when the maximized id matches no node", () => {
    useViewportStore.setState({ maximizedViewportId: "vp-gone" });

    render(<WorkspacePage />);

    expect(screen.getByTestId("layout-renderer")).toBeInTheDocument();
    expect(screen.queryByTestId("viewport-shell")).not.toBeInTheDocument();
  });

  it("falls back to the full layout when the maximized id is a split node", () => {
    useViewportStore.setState({ maximizedViewportId: "split-root" });

    render(<WorkspacePage />);

    expect(screen.getByTestId("layout-renderer")).toBeInTheDocument();
    expect(screen.queryByTestId("viewport-shell")).not.toBeInTheDocument();
  });
});

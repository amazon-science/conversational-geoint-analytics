/**
 * Contract of LayoutSelector (components/header/layout-selector.tsx):
 *
 * - Renders nothing when there is no active workspace in the workspace
 *   store.
 * - When a workspace is active, renders a "Layout" trigger button.
 * - Clicking the trigger opens a dropdown with one item per preset in
 *   PRESET_LAYOUTS (@fangorn/core), using friendly display names
 *   ("Analysis", "Briefing", "Builder"; unknown keys fall back to the raw
 *   key).
 * - Clicking a preset item invokes the viewport store's loadPreset with
 *   that preset key — observable as the store's layout being replaced by a
 *   deep copy of the preset tree and active/maximized viewport ids being
 *   reset.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

import { LayoutSelector } from "@/components/header/layout-selector";
import { useWorkspaceStore, useViewportStore } from "@/lib/store";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";

// --- Boundary mocks ---

// The shared lucide-react mock does not export every icon this tree needs
// (LayoutGrid, ...); extend it with an on-demand Proxy.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const make = (name: string) => {
    const Icon = ReactLib.forwardRef(
      (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
        ReactLib.createElement("svg", {
          ref,
          "data-testid": `lucide-${name.toLowerCase()}`,
          ...props,
        }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  const cache: Record<string, unknown> = {};
  return new Proxy(actual, {
    get(target, prop: string) {
      if (prop in target) return target[prop];
      if (typeof prop === "string" && /^[A-Z]/.test(prop)) {
        cache[prop] = cache[prop] ?? make(prop);
        return cache[prop];
      }
      return undefined;
    },
  });
});

const workspace = {
  id: "ws-1",
  name: "Test WS",
  workspace_type: "team" as const,
  owner_id: "u1",
  created_at: "2026-01-01T00:00:00Z",
  archived_at: null,
  settings: {},
};

const sentinelLayout = {
  type: "viewport" as const,
  id: "sentinel",
  viewport: "chat" as const,
};

beforeEach(() => {
  useWorkspaceStore.getState().clearActiveWorkspace();
  useViewportStore.setState({
    layout: sentinelLayout,
    activeViewportId: "sentinel",
    maximizedViewportId: "sentinel",
  });
});

async function openMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: /layout/i }));
  await screen.findByRole("menu");
}

describe("LayoutSelector", () => {
  it("renders nothing when there is no active workspace", () => {
    const { container } = render(<LayoutSelector />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows one friendly-named menu item per preset layout", async () => {
    useWorkspaceStore.getState().setActiveWorkspace(workspace.id, workspace);
    const user = userEvent.setup();
    render(<LayoutSelector />);
    await openMenu(user);

    expect(
      screen.getByRole("menuitem", { name: "Analysis" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: "Briefing" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: "Builder" }),
    ).toBeInTheDocument();
    // Exactly one item per key in PRESET_LAYOUTS.
    expect(screen.getAllByRole("menuitem")).toHaveLength(
      Object.keys(PRESET_LAYOUTS).length,
    );
  });

  it("loads the chosen preset into the viewport store and resets viewport selection", async () => {
    useWorkspaceStore.getState().setActiveWorkspace(workspace.id, workspace);
    const user = userEvent.setup();
    render(<LayoutSelector />);
    await openMenu(user);

    await user.click(screen.getByRole("menuitem", { name: "Briefing" }));

    const state = useViewportStore.getState();
    expect(state.layout).toEqual(PRESET_LAYOUTS.briefing);
    // Deep copy, not the shared PRESET_LAYOUTS reference.
    expect(state.layout).not.toBe(PRESET_LAYOUTS.briefing);
    expect(state.activeViewportId).toBeNull();
    expect(state.maximizedViewportId).toBeNull();
  });

  it("loads a different preset when another item is chosen", async () => {
    useWorkspaceStore.getState().setActiveWorkspace(workspace.id, workspace);
    const user = userEvent.setup();
    render(<LayoutSelector />);
    await openMenu(user);

    await user.click(screen.getByRole("menuitem", { name: "Analysis" }));

    expect(useViewportStore.getState().layout).toEqual(
      PRESET_LAYOUTS.analysis,
    );
  });
});

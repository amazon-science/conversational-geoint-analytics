/**
 * Contract of WorkspacePicker (components/header/workspace-picker.tsx):
 *
 * - Renders nothing at all when there is no active workspace in the
 *   workspace store.
 * - When a workspace is active, renders a trigger button showing the
 *   active workspace's name.
 * - Clicking the trigger opens a dropdown listing every workspace returned
 *   by the warden listWorkspaces API (data.items), each as a link to
 *   /workspace/<id>; the entry matching the active workspace is marked
 *   "current" (and only that one).
 * - The dropdown always ends with an "All workspaces" link to /home.
 * - When the workspace list has not loaded (no data / no items), only the
 *   "All workspaces" entry is shown.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { WorkspacePicker } from "@/components/header/workspace-picker";
import { useWorkspaceStore } from "@/lib/store";

// --- Boundary mocks ---

// The shared lucide-react mock does not export every icon this tree needs
// (Layers, ChevronDown, ...); extend it with an on-demand Proxy.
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

// SDK network boundary feeding the useWorkspaces react-query hook.
const mockListWorkspaces = jest.fn();
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    warden: {
      listWorkspaces: (...args: unknown[]) => mockListWorkspaces(...args),
    },
  }),
}));

const wsAlpha = {
  id: "ws-alpha",
  name: "Alpha Ops",
  workspace_type: "team" as const,
  owner_id: "u1",
  created_at: "2026-01-01T00:00:00Z",
  archived_at: null,
  settings: {},
};
const wsBravo = { ...wsAlpha, id: "ws-bravo", name: "Bravo Intel" };

// Radix dropdown menus rendered in jsdom do not pick up collection items
// that appear from a later async re-render, so tests that need the list
// prime the react-query cache (the hook's own query key) so the data is
// present on first render — exactly the steady-state the user sees.
function renderPicker(opts: { primeList?: boolean } = { primeList: true }) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  if (opts.primeList) {
    queryClient.setQueryData(["workspaces", undefined], {
      items: [wsAlpha, wsBravo],
    });
  }
  return render(
    <QueryClientProvider client={queryClient}>
      <WorkspacePicker />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  useWorkspaceStore.getState().clearActiveWorkspace();
  mockListWorkspaces.mockResolvedValue({ items: [wsAlpha, wsBravo] });
});

describe("WorkspacePicker", () => {
  it("renders nothing when there is no active workspace", () => {
    const { container } = renderPicker();
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the active workspace name on the trigger", () => {
    useWorkspaceStore.getState().setActiveWorkspace(wsAlpha.id, wsAlpha);
    renderPicker();
    expect(
      screen.getByRole("button", { name: /alpha ops/i }),
    ).toBeInTheDocument();
  });

  it("lists all workspaces as links and marks the active one as current", async () => {
    useWorkspaceStore.getState().setActiveWorkspace(wsAlpha.id, wsAlpha);
    const user = userEvent.setup();
    renderPicker();

    await user.click(screen.getByRole("button", { name: /alpha ops/i }));
    await screen.findByRole("menu");

    const alphaItem = screen.getByRole("link", { name: /alpha ops/i });
    const bravoItem = screen.getByRole("link", { name: /bravo intel/i });
    expect(alphaItem).toHaveAttribute("href", "/workspace/ws-alpha");
    expect(bravoItem).toHaveAttribute("href", "/workspace/ws-bravo");

    // Only the active workspace carries the "current" marker.
    expect(alphaItem).toHaveTextContent(/current/i);
    expect(bravoItem).not.toHaveTextContent(/current/i);
  });

  it("marks the other workspace current when it is the active one", async () => {
    useWorkspaceStore.getState().setActiveWorkspace(wsBravo.id, wsBravo);
    const user = userEvent.setup();
    renderPicker();

    await user.click(screen.getByRole("button", { name: /bravo intel/i }));
    await screen.findByRole("menu");

    expect(
      screen.getByRole("link", { name: /bravo intel/i }),
    ).toHaveTextContent(/current/i);
    expect(
      screen.getByRole("link", { name: /alpha ops/i }),
    ).not.toHaveTextContent(/current/i);
  });

  it('always offers an "All workspaces" link to /home', async () => {
    useWorkspaceStore.getState().setActiveWorkspace(wsAlpha.id, wsAlpha);
    const user = userEvent.setup();
    renderPicker();

    await user.click(screen.getByRole("button", { name: /alpha ops/i }));
    await screen.findByRole("menu");

    expect(
      screen.getByRole("link", { name: /all workspaces/i }),
    ).toHaveAttribute("href", "/home");
  });

  it("shows only the All workspaces entry while the list has not loaded", async () => {
    // Never-resolving query -> data stays undefined.
    mockListWorkspaces.mockReturnValue(new Promise(() => {}));
    useWorkspaceStore.getState().setActiveWorkspace(wsAlpha.id, wsAlpha);
    const user = userEvent.setup();
    renderPicker({ primeList: false });

    await user.click(screen.getByRole("button", { name: /alpha ops/i }));
    await screen.findByRole("menu");

    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveTextContent(/all workspaces/i);
  });
});

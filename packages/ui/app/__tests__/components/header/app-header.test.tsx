/**
 * Contract of AppHeader (components/header/app-header.tsx):
 *
 * - Always renders:
 *     * the "Fangorn" brand link pointing to /home,
 *     * the notification bell,
 *     * the user menu (avatar button).
 * - When NO workspace is active:
 *     * no Home icon link, no workspace picker, no layout selector and no
 *       share (workspace members) button are rendered.
 * - When a workspace IS active:
 *     * a "Home" icon link to /home appears,
 *     * the workspace picker trigger shows the active workspace's name,
 *     * the "Layout" selector trigger appears,
 *     * the "Workspace members" share button appears.
 *
 * The children are rendered for real (same-layer modules are not mocked);
 * only true boundaries (auth session, SDK network client, next-themes) are
 * stubbed.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { AppHeader } from "@/components/header/app-header";
import { useWorkspaceStore } from "@/lib/store";

// --- Boundary mocks ---

// The shared lucide-react mock does not export every icon this tree needs
// (TreePine, Home, Layers, Bell, Users, ...); extend it with a Proxy.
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

// Auth boundary (session) — feeds UserMenu.
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: { name: "Test User", email: "test@example.com" },
    isAuthenticated: true,
    isLoading: false,
    logout: jest.fn(),
  }),
}));

// SDK network boundary — feeds WorkspacePicker's useWorkspaces query.
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    warden: {
      listWorkspaces: jest.fn().mockResolvedValue({ items: [] }),
    },
  }),
}));

// next-themes boundary (used by the ThemeToggle inside UserMenu).
jest.mock("next-themes", () => ({
  useTheme: () => ({ setTheme: jest.fn(), resolvedTheme: "light" }),
}));

const workspace = {
  id: "ws-7",
  name: "Maritime Watch",
  workspace_type: "team" as const,
  owner_id: "u1",
  created_at: "2026-01-01T00:00:00Z",
  archived_at: null,
  settings: {},
};

function renderHeader() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <AppHeader />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useWorkspaceStore.getState().clearActiveWorkspace();
});

describe("AppHeader without an active workspace", () => {
  it("renders the Fangorn brand link to /home", () => {
    renderHeader();
    const brand = screen.getByRole("link", { name: /fangorn/i });
    expect(brand).toHaveAttribute("href", "/home");
  });

  it("renders the notification bell and the user menu", () => {
    renderHeader();
    expect(screen.getByTitle("Notifications")).toBeInTheDocument();
    // User menu avatar shows initials for the mocked user.
    expect(screen.getByText("TU")).toBeInTheDocument();
  });

  it("hides workspace-scoped controls (home icon, picker, layout, share)", () => {
    renderHeader();
    expect(screen.queryByTitle("Home")).not.toBeInTheDocument();
    expect(screen.queryByText("Maritime Watch")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /layout/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTitle("Workspace members"),
    ).not.toBeInTheDocument();
  });
});

describe("AppHeader with an active workspace", () => {
  beforeEach(() => {
    useWorkspaceStore.getState().setActiveWorkspace(workspace.id, workspace);
  });

  it("shows the Home icon link pointing to /home", () => {
    renderHeader();
    const homeLink = screen.getByTitle("Home");
    expect(homeLink).toHaveAttribute("href", "/home");
  });

  it("shows the workspace picker with the active workspace name", () => {
    renderHeader();
    expect(
      screen.getByRole("button", { name: /maritime watch/i }),
    ).toBeInTheDocument();
  });

  it("shows the layout selector trigger", () => {
    renderHeader();
    expect(
      screen.getByRole("button", { name: /layout/i }),
    ).toBeInTheDocument();
  });

  it("shows the workspace members share button", () => {
    renderHeader();
    expect(screen.getByTitle("Workspace members")).toBeInTheDocument();
  });

  it("still renders the brand link, bell and user menu", () => {
    renderHeader();
    expect(screen.getByRole("link", { name: /fangorn/i })).toHaveAttribute(
      "href",
      "/home",
    );
    expect(screen.getByTitle("Notifications")).toBeInTheDocument();
    expect(screen.getByText("TU")).toBeInTheDocument();
  });
});

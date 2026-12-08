/**
 * WorkspaceCard contract (components/workspace/workspace-card.tsx)
 *
 * Renders a single workspace summary as a card wrapped in a link to
 * /workspace/<id>. Observable contract:
 *
 * Rendering:
 *  - Shows the workspace name, the caller's role as a badge, the member
 *    count, and the created_at date formatted as "Mon D, YYYY".
 *  - Role badge styling varies by Warden role (owner/member/viewer, with a
 *    muted fallback for anything else).
 *
 * Share button (all roles):
 *  - Clicking "Share" pops out a floating "members" viewport carrying the
 *    workspace id in its state (observable via the viewport store).
 *  - Clicking "Share" again while THIS workspace's members viewport is the
 *    floating viewport closes it (toggle).
 *  - If a different floating viewport is open (other type, or members for a
 *    different workspace), Share replaces it with this workspace's members
 *    viewport instead of closing.
 *  - Clicking Share must not navigate (the click is inside a link but is
 *    preventDefault-ed).
 *
 * Manage button (owner only):
 *  - Rendered only when workspace.role === "owner".
 *  - Clicking opens the ManageWorkspaceDialog for this workspace (the
 *    dialog fetches the workspace via warden.getWorkspace(id)).
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks (SDK client used by the nested ManageWorkspaceDialog) ---

const mockGetWorkspace = jest.fn();
const mockClient = {
  warden: {
    getWorkspace: (...args: unknown[]) => mockGetWorkspace(...args),
    updateWorkspace: jest.fn(),
    deleteWorkspace: jest.fn(),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// The shared lucide-react manual mock is missing some icons used by the card
// and the nested manage dialog — extend it rather than replacing it.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const icon = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      ReactLib.createElement("svg", {
        "data-testid": `lucide-${name.toLowerCase()}`,
        ...props,
      });
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return {
    ...actual,
    Users: actual.Users ?? icon("Users"),
    UserPlus: actual.UserPlus ?? icon("UserPlus"),
    Settings: actual.Settings ?? icon("Settings"),
    Pencil: actual.Pencil ?? icon("Pencil"),
    Trash2: actual.Trash2 ?? icon("Trash2"),
  };
});

import { WorkspaceCard } from "@/components/workspace/workspace-card";
import { useViewportStore } from "@/lib/store/viewport-slice";

// --- Fixtures ----------------------------------------------------------------

const BASE_WS = {
  id: "ws-1",
  name: "Maritime Ops",
  role: "member" as const,
  member_count: 7,
  created_at: "2026-04-15T12:00:00Z",
};

const OWNER_WS = { ...BASE_WS, id: "ws-own", name: "My Space", role: "owner" as const };

function renderCard(workspace = BASE_WS) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <WorkspaceCard workspace={workspace} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  useViewportStore.setState({ floatingViewport: null });
  mockGetWorkspace.mockResolvedValue({
    id: OWNER_WS.id,
    name: OWNER_WS.name,
    workspace_type: "team",
    created_at: "2026-04-15T12:00:00Z",
    archived_at: null,
    settings: {},
  });
});

// --- Rendering ----------------------------------------------------------------

describe("rendering", () => {
  it("links the card to the workspace page", () => {
    renderCard();
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "/workspace/ws-1",
    );
  });

  it("shows name, role badge, member count and formatted creation date", () => {
    renderCard();
    expect(screen.getByText("Maritime Ops")).toBeInTheDocument();
    expect(screen.getByText("member")).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument();
    // created_at formatted as short-month day, year
    expect(
      screen.getByText(
        new Date(BASE_WS.created_at).toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
          year: "numeric",
        }),
      ),
    ).toBeInTheDocument();
  });

  it("color-codes each Warden role and falls back for unknown roles", () => {
    // The badge's color treatment is the user-visible distinction between
    // roles; with Tailwind the emitted class tokens are that treatment.
    const { unmount: u1 } = renderCard({ ...BASE_WS, role: "owner" });
    const ownerBadge = screen.getByText("owner");
    u1();
    const { unmount: u2 } = renderCard({ ...BASE_WS, role: "member" });
    const memberBadge = screen.getByText("member");
    u2();
    const { unmount: u3 } = renderCard({ ...BASE_WS, role: "viewer" });
    const viewerBadge = screen.getByText("viewer");
    u3();
    renderCard({ ...BASE_WS, role: "stranger" as never });
    const unknownBadge = screen.getByText("stranger");

    const styles = [ownerBadge, memberBadge, viewerBadge, unknownBadge].map(
      (el) => el.className,
    );
    // All four role treatments must be distinct from one another.
    expect(new Set(styles).size).toBe(4);
    // Every real Warden role gets a colour; only unknown roles are muted.
    for (const badge of [ownerBadge, memberBadge, viewerBadge]) {
      expect(badge.className).not.toContain("bg-muted");
    }
    expect(unknownBadge.className).toContain("bg-muted");
  });

  it("hides the Manage button for non-owners", () => {
    renderCard(); // member
    expect(
      screen.queryByRole("button", { name: /manage/i }),
    ).not.toBeInTheDocument();
  });

  it("shows the Manage button for owners", () => {
    renderCard(OWNER_WS);
    expect(screen.getByRole("button", { name: /manage/i })).toBeInTheDocument();
  });
});

// --- Share toggle ---------------------------------------------------------------

describe("share button", () => {
  it("pops out a members viewport for this workspace", async () => {
    const user = userEvent.setup();
    renderCard();

    await user.click(screen.getByRole("button", { name: /share/i }));

    expect(useViewportStore.getState().floatingViewport).toEqual({
      type: "members",
      state: { workspaceId: "ws-1" },
    });
  });

  it("closes the floating viewport when it is already this workspace's members panel", async () => {
    const user = userEvent.setup();
    useViewportStore.setState({
      floatingViewport: { type: "members", state: { workspaceId: "ws-1" } },
    });
    renderCard();

    await user.click(screen.getByRole("button", { name: /share/i }));

    expect(useViewportStore.getState().floatingViewport).toBeNull();
  });

  it("replaces a members viewport opened for a DIFFERENT workspace", async () => {
    const user = userEvent.setup();
    useViewportStore.setState({
      floatingViewport: { type: "members", state: { workspaceId: "ws-other" } },
    });
    renderCard();

    await user.click(screen.getByRole("button", { name: /share/i }));

    expect(useViewportStore.getState().floatingViewport).toEqual({
      type: "members",
      state: { workspaceId: "ws-1" },
    });
  });

  it("replaces a floating viewport of a different type", async () => {
    const user = userEvent.setup();
    useViewportStore.setState({
      floatingViewport: { type: "map", state: { workspaceId: "ws-1" } },
    });
    renderCard();

    await user.click(screen.getByRole("button", { name: /share/i }));

    expect(useViewportStore.getState().floatingViewport).toEqual({
      type: "members",
      state: { workspaceId: "ws-1" },
    });
  });
});

// --- Manage dialog ---------------------------------------------------------------

describe("manage button", () => {
  it("opens the manage dialog for this workspace", async () => {
    const user = userEvent.setup();
    renderCard(OWNER_WS);

    expect(screen.queryByText("Manage workspace")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /manage/i }));

    // Dialog fetches this workspace and renders its management UI.
    await waitFor(() =>
      expect(screen.getByText("Manage workspace")).toBeInTheDocument(),
    );
    expect(mockGetWorkspace).toHaveBeenCalledWith("ws-own");
    // The dialog shows the fetched workspace's id in its Info section, and
    // the workspace name now appears twice (card + dialog name field).
    expect(await screen.findByText("ws-own")).toBeInTheDocument();
    expect(screen.getAllByText("My Space").length).toBeGreaterThanOrEqual(2);
  });
});

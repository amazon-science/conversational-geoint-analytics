/**
 * Contract for app/workspace/[workspaceId]/layout.tsx (WorkspaceLayout):
 *
 * - Reads `workspaceId` from route params and fetches the workspace via
 *   useWorkspace(workspaceId).
 * - While the workspace query is loading, it renders the AppHeader plus a
 *   spinner — children are NOT rendered yet.
 * - If the query errors with NotFoundError, OR loading finished with no
 *   workspace, it renders a "Workspace not found" message with a
 *   "Back to workspaces" button that router.push()es to "/home".
 *   Children are NOT rendered.
 * - On success it renders AppHeader + WorkspaceShell wrapping the children.
 * - While mounted with a loaded workspace, the workspace is synced into the
 *   workspace store (activeWorkspaceId/activeWorkspace) and onto the SDK
 *   client (client.workspace = id).
 * - On unmount, all workspace-scoped state is torn down: the active
 *   workspace is cleared from the store, dependent slices are reset
 *   (e.g. selection), and client.workspace is set back to null.
 * - When the viewport store has a floatingViewport, a FloatingViewport is
 *   rendered with that viewport's type and state; otherwise it is absent.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NotFoundError } from "@fangorn/core";

// --- Boundary mocks --------------------------------------------------------

const mockPush = jest.fn();
let mockWorkspaceId = "ws-1";

jest.mock("next/navigation", () => ({
  useParams: () => ({ workspaceId: mockWorkspaceId }),
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

// Network boundary: the react-query workspace fetch.
let mockWorkspaceQuery: {
  data: { id: string; name?: string } | undefined;
  isLoading: boolean;
  error: Error | null;
} = { data: undefined, isLoading: true, error: null };

jest.mock("@/hooks/use-workspaces", () => ({
  useWorkspace: (id: string | null) => {
    mockUseWorkspaceCalls.push(id);
    return mockWorkspaceQuery;
  },
}));
const mockUseWorkspaceCalls: (string | null)[] = [];

// SDK client boundary (mutated by the layout via useWorkspaceSync).
const mockClient: { workspace: string | null } = { workspace: null };
jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// Side-effect hooks that attach global listeners / open SSE streams.
jest.mock("@/hooks/use-keyboard-shortcuts", () => ({
  useKeyboardShortcuts: jest.fn(),
}));
const mockUseWorkspaceEvents = jest.fn();
jest.mock("@/hooks/use-workspace-events", () => ({
  useWorkspaceEvents: (id: string | undefined) => mockUseWorkspaceEvents(id),
}));

// Heavy child components (different layer) — replace with markers that
// expose the props the layout passes.
jest.mock("@/components/header/app-header", () => ({
  AppHeader: () => <div data-testid="app-header" />,
}));
jest.mock("@/components/workspace/workspace-shell", () => ({
  WorkspaceShell: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="workspace-shell">{children}</div>
  ),
}));
jest.mock("@/components/viewport/floating-viewport", () => ({
  FloatingViewport: ({
    type,
    state,
  }: {
    type: string;
    state?: Record<string, unknown>;
  }) => (
    <div
      data-testid="floating-viewport"
      data-type={type}
      data-state={JSON.stringify(state ?? null)}
    />
  ),
}));

// Import after mocks — real zustand stores are used deliberately so the
// tests observe actual store effects, not mock plumbing.
import WorkspaceLayout from "@/app/workspace/[workspaceId]/layout";
import { useWorkspaceStore, useViewportStore } from "@/lib/store";
import { useSelectionStore } from "@/lib/store/selection-slice";

// --- Helpers ---------------------------------------------------------------

function setQuery(overrides: Partial<typeof mockWorkspaceQuery>) {
  mockWorkspaceQuery = {
    data: undefined,
    isLoading: false,
    error: null,
    ...overrides,
  };
}

function renderLayout() {
  return render(
    <WorkspaceLayout>
      <div data-testid="page-content">the page</div>
    </WorkspaceLayout>,
  );
}

describe("WorkspaceLayout", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockUseWorkspaceCalls.length = 0;
    mockWorkspaceId = "ws-1";
    mockClient.workspace = null;
    setQuery({ isLoading: true });
    useWorkspaceStore.setState({
      activeWorkspaceId: null,
      activeWorkspace: null,
    });
    useViewportStore.setState({ floatingViewport: null });
    useSelectionStore.getState().reset();
  });

  it("fetches the workspace from the route param and subscribes to its events", () => {
    setQuery({ isLoading: true });
    mockWorkspaceId = "ws-route-42";

    renderLayout();

    expect(mockUseWorkspaceCalls).toContain("ws-route-42");
    expect(mockUseWorkspaceEvents).toHaveBeenCalledWith("ws-route-42");
    // Loading: header + spinner, but no page content yet
    expect(screen.getByTestId("app-header")).toBeInTheDocument();
    expect(screen.queryByTestId("page-content")).not.toBeInTheDocument();
    expect(screen.queryByText("Workspace not found")).not.toBeInTheDocument();
  });

  it("does not mark a workspace active while loading", () => {
    setQuery({ isLoading: true });

    renderLayout();

    expect(useWorkspaceStore.getState().activeWorkspaceId).toBeNull();
    expect(mockClient.workspace).toBeNull();
  });

  describe("not-found state", () => {
    it("shows 'Workspace not found' when the query fails with NotFoundError", () => {
      setQuery({
        isLoading: false,
        error: new NotFoundError("workspace ws-1 not found"),
      });

      renderLayout();

      expect(screen.getByText("Workspace not found")).toBeInTheDocument();
      expect(screen.queryByTestId("page-content")).not.toBeInTheDocument();
      expect(screen.queryByTestId("workspace-shell")).not.toBeInTheDocument();
    });

    it("shows 'Workspace not found' when loading finished without a workspace", () => {
      setQuery({ isLoading: false, data: undefined, error: null });

      renderLayout();

      expect(screen.getByText("Workspace not found")).toBeInTheDocument();
      expect(screen.queryByTestId("page-content")).not.toBeInTheDocument();
    });

    it("navigates back to /home when 'Back to workspaces' is clicked", async () => {
      const user = userEvent.setup();
      setQuery({ isLoading: false });
      renderLayout();

      await user.click(
        screen.getByRole("button", { name: /back to workspaces/i }),
      );

      expect(mockPush).toHaveBeenCalledWith("/home");
    });

    it("does not treat a non-NotFound error with data as not-found", () => {
      // Stale data + transient error: workspace still renders
      setQuery({
        isLoading: false,
        data: { id: "ws-1", name: "W" },
        error: new Error("boom"),
      });

      renderLayout();

      expect(screen.queryByText("Workspace not found")).not.toBeInTheDocument();
      expect(screen.getByTestId("page-content")).toBeInTheDocument();
    });
  });

  describe("auth-error states", () => {
    it("shows a session-expired message (not 'not found') on a 401", () => {
      // The layout starts the login flow via window.location, which jsdom
      // reports through console.error — swallow it.
      const consoleError = jest
        .spyOn(console, "error")
        .mockImplementation(() => {});
      try {
        setQuery({
          isLoading: false,
          error: Object.assign(new Error("unauthorized"), { status: 401 }),
        });

        renderLayout();

        expect(screen.getByText(/signing you back in/i)).toBeInTheDocument();
        expect(
          screen.queryByText("Workspace not found"),
        ).not.toBeInTheDocument();
        expect(screen.queryByTestId("page-content")).not.toBeInTheDocument();
      } finally {
        consoleError.mockRestore();
      }
    });

    it("shows a no-access message on a 403 and returns to /home", async () => {
      const user = userEvent.setup();
      setQuery({
        isLoading: false,
        error: Object.assign(new Error("forbidden"), { status: 403 }),
      });

      renderLayout();

      expect(
        screen.getByText("You do not have access to this workspace"),
      ).toBeInTheDocument();
      expect(screen.queryByText("Workspace not found")).not.toBeInTheDocument();
      expect(screen.queryByTestId("page-content")).not.toBeInTheDocument();

      await user.click(
        screen.getByRole("button", { name: /back to workspaces/i }),
      );
      expect(mockPush).toHaveBeenCalledWith("/home");
    });
  });

  describe("loaded workspace", () => {
    it("renders header, shell, and the page children", () => {
      setQuery({ isLoading: false, data: { id: "ws-1", name: "Alpha" } });

      renderLayout();

      expect(screen.getByTestId("app-header")).toBeInTheDocument();
      const shell = screen.getByTestId("workspace-shell");
      expect(shell).toContainElement(screen.getByTestId("page-content"));
    });

    it("syncs the workspace into the store and onto the SDK client", () => {
      setQuery({ isLoading: false, data: { id: "ws-1", name: "Alpha" } });

      renderLayout();

      const state = useWorkspaceStore.getState();
      expect(state.activeWorkspaceId).toBe("ws-1");
      expect(state.activeWorkspace).toEqual({ id: "ws-1", name: "Alpha" });
      expect(mockClient.workspace).toBe("ws-1");
    });

    it("tears down workspace-scoped state on unmount", () => {
      setQuery({ isLoading: false, data: { id: "ws-1", name: "Alpha" } });
      const { unmount } = renderLayout();

      // Dirty a dependent slice so we can observe the reset
      useSelectionStore.getState().setHoveredFeature("feat-1");
      expect(useWorkspaceStore.getState().activeWorkspaceId).toBe("ws-1");

      unmount();

      expect(useWorkspaceStore.getState().activeWorkspaceId).toBeNull();
      expect(useWorkspaceStore.getState().activeWorkspace).toBeNull();
      expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();
      expect(mockClient.workspace).toBeNull();
    });

    it("does not render a floating viewport when none is open", () => {
      setQuery({ isLoading: false, data: { id: "ws-1" } });

      renderLayout();

      expect(
        screen.queryByTestId("floating-viewport"),
      ).not.toBeInTheDocument();
    });

    it("renders the floating viewport with its type and state when open", () => {
      setQuery({ isLoading: false, data: { id: "ws-1" } });
      useViewportStore.setState({
        floatingViewport: { type: "chat", state: { chatId: "c-9" } },
      });

      renderLayout();

      const fv = screen.getByTestId("floating-viewport");
      expect(fv).toHaveAttribute("data-type", "chat");
      expect(fv).toHaveAttribute(
        "data-state",
        JSON.stringify({ chatId: "c-9" }),
      );
    });
  });
});

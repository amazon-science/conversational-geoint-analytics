/**
 * Contract for app/home/page.tsx (HomePage):
 *
 * - Renders a "Workspaces" heading and a "Create workspace" button.
 * - While the workspace list query is loading, renders pulsing skeleton
 *   placeholders and neither the empty state nor any workspace cards.
 * - When the query resolves with zero workspaces, renders the empty-state
 *   message "No workspaces yet. Create one to get started." and no cards.
 * - When the query resolves with workspaces, renders one WorkspaceCard per
 *   workspace (each showing the workspace name, linking to
 *   /workspace/<id>) and no empty-state message.
 * - Clicking "Create workspace" opens the CreateWorkspaceDialog (dialog
 *   titled "Create workspace" becomes visible); the dialog is closed
 *   initially.
 *
 * Boundaries mocked: the @fangorn/react SDK client (network) and
 * next/navigation (router). Everything else — react-query hooks, the page,
 * the cards, the dialog — is real.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import HomePage from "@/app/home/page";

const mockListWorkspaces = jest.fn();
const mockCreateWorkspace = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    warden: {
      listWorkspaces: (...args: unknown[]) => mockListWorkspaces(...args),
      createWorkspace: (...args: unknown[]) => mockCreateWorkspace(...args),
      getWorkspace: jest.fn(),
      deleteWorkspace: jest.fn(),
    },
  }),
}));

// The project-wide lucide-react mock (via moduleNameMapper) does not export
// every icon used by WorkspaceCard (Users, UserPlus, Settings). Wrap it in a
// Proxy so missing icons fall back to a generic stub instead of `undefined`.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const React = jest.requireActual("react");
  const stubs: Record<string, unknown> = {};
  return new Proxy(actual, {
    get(target, prop: string) {
      if (prop in target) return target[prop];
      if (typeof prop !== "string" || !/^[A-Z]/.test(prop)) return undefined;
      if (!stubs[prop]) {
        const Stub = (props: Record<string, unknown>) =>
          React.createElement("svg", {
            "data-testid": `lucide-${prop.toLowerCase()}`,
            ...props,
          });
        Stub.displayName = `Lucide${prop}`;
        stubs[prop] = Stub;
      }
      return stubs[prop];
    },
  });
});

jest.mock("next/navigation", () => ({
  useRouter: () => ({
    push: jest.fn(),
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
  usePathname: () => "/home",
}));

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <HomePage />
    </QueryClientProvider>,
  );
}

const workspaces = [
  {
    id: "ws-1",
    name: "Maritime Analysis",
    role: "owner" as const,
    member_count: 4,
    created_at: "2026-01-15T00:00:00Z",
  },
  {
    id: "ws-2",
    name: "Weather Events",
    role: "member" as const,
    member_count: 2,
    created_at: "2026-02-20T00:00:00Z",
  },
];

beforeEach(() => {
  jest.clearAllMocks();
});

describe("HomePage", () => {
  it("renders heading, subtitle, and create button", async () => {
    mockListWorkspaces.mockResolvedValue({ items: [] });
    renderPage();

    expect(
      screen.getByRole("heading", { name: "Workspaces" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Recent and shared workspaces"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /create workspace/i }),
    ).toBeInTheDocument();
    // let the query settle to avoid act() warnings
    await waitFor(() =>
      expect(screen.queryByTestId("workspace-card")).not.toBeInTheDocument(),
    );
  });

  it("shows loading skeletons (not empty state or cards) while fetching", () => {
    // never resolves -> stays in loading state
    mockListWorkspaces.mockReturnValue(new Promise(() => {}));
    const { container } = renderPage();

    expect(container.querySelectorAll(".animate-pulse")).toHaveLength(3);
    expect(
      screen.queryByText(/No workspaces yet/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId("workspace-card")).not.toBeInTheDocument();
  });

  it("shows the empty state when the query resolves with no workspaces", async () => {
    mockListWorkspaces.mockResolvedValue({ items: [] });
    const { container } = renderPage();

    expect(
      await screen.findByText("No workspaces yet. Create one to get started."),
    ).toBeInTheDocument();
    expect(container.querySelectorAll(".animate-pulse")).toHaveLength(0);
    expect(screen.queryByTestId("workspace-card")).not.toBeInTheDocument();
  });

  it("renders a card per workspace with name and link when data loads", async () => {
    mockListWorkspaces.mockResolvedValue({ items: workspaces });
    renderPage();

    expect(await screen.findByText("Maritime Analysis")).toBeInTheDocument();
    expect(screen.getByText("Weather Events")).toBeInTheDocument();
    expect(screen.getAllByTestId("workspace-card")).toHaveLength(2);
    expect(
      screen.queryByText(/No workspaces yet/i),
    ).not.toBeInTheDocument();

    const link = screen.getByRole("link", { name: /Maritime Analysis/ });
    expect(link).toHaveAttribute("href", "/workspace/ws-1");
  });

  it("treats a response without items as an empty list", async () => {
    mockListWorkspaces.mockResolvedValue({});
    renderPage();

    expect(
      await screen.findByText(/No workspaces yet/i),
    ).toBeInTheDocument();
  });

  it("opens the create-workspace dialog when the button is clicked", async () => {
    mockListWorkspaces.mockResolvedValue({ items: [] });
    const user = userEvent.setup();
    renderPage();
    await screen.findByText(/No workspaces yet/i);

    // dialog closed initially
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: /create workspace/i }),
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toBeInTheDocument();
    expect(
      screen.getByText("Set up a new workspace for your team or personal use."),
    ).toBeInTheDocument();
  });
});

/**
 * DataSourcesViewport contract (components/viewports/data-sources-viewport.tsx)
 *
 * The viewport is now a one-line adapter: it renders the shared
 * `ServerExplorer` under the title "Data Sources". /admin renders the same
 * component. There is no second, lesser rendering of the registry — an operator
 * opening this viewport gets the operations facet and the curation controls
 * here, rather than having to go somewhere else for them.
 *
 * What this file pins is the SURFACE, not the explorer's internals (those are
 * __tests__/components/mcp/server-explorer.test.tsx):
 *
 *  - The explorer renders here, titled "Data Sources", listing the servers the
 *    gateway returns with the caller's reachable tool count.
 *  - Loading -> a spinner. Empty registry -> "No MCP servers registered."
 *  - A listServers FAILURE renders an explicit error state — "Could not load the
 *    MCP registry" plus the error's own message — and NOT the empty state.
 *
 *    This is the regression guard, and it is why the previous version of this
 *    file was wrong. It documented the opposite: "listServers throwing ->
 *    swallowed; treated exactly like an empty list". That swallowing was a bug.
 *    A 403 from Xylem, an expired session and a dead gateway all rendered as
 *    "No data sources registered.", which reads as a true statement about the
 *    registry. A test that pins a bug in place is worse than no test.
 *
 *  - The bespoke tree this replaced rendered `description`, `tool_count` and a
 *    `tools` array off the server row. The contract projection has never
 *    carried a description or nested tools, so that markup was unreachable —
 *    which is why nothing here asserts on it.
 *  - Capability, not surface, decides the facets: a member gets no facet tab
 *    bar, an operator gets the operations facet in this viewport too.
 *
 * Boundaries mocked: the gateway client (network) and the auth session (which
 * is what usePermissions resolves capability from). Everything between — the
 * explorer, the registry hooks, react-query — is real.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

const mockListServers = jest.fn();
const mockListServerTools = jest.fn();
const mockGetServerOperations = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    gateway: {
      listServers: (...args: unknown[]) => mockListServers(...args),
      listServerTools: (...args: unknown[]) => mockListServerTools(...args),
      getServerOperations: (...args: unknown[]) =>
        mockGetServerOperations(...args),
    },
  }),
}));

// The session boundary — `role` is what grants the operations facet.
let mockRole = "user";
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: { id: "u-1", name: "Jane Doe", role: mockRole },
    isAuthenticated: true,
    isLoading: false,
    logout: jest.fn(),
  }),
}));

import { DataSourcesViewport } from "@/components/viewports/data-sources-viewport";

// --- Fixtures ---------------------------------------------------------------

const ESRI = {
  id: "srv-esri",
  name: "ESRI Feature Server",
  transport: "streamable-http",
  tool_group: null,
  health_status: "healthy",
  last_seen: "2026-08-20T10:00:00Z",
  tool_count: 2,
};

/** No name, so the row falls back to the id. */
const BARE = {
  id: "srv-bare",
  name: "",
  transport: "stdio",
  tool_group: null,
  health_status: "degraded",
  last_seen: null,
  tool_count: 0,
};

function renderViewport() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <DataSourcesViewport id="vp-ds" />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = "user";
  mockListServers.mockResolvedValue({ items: [ESRI], has_more: false });
  mockListServerTools.mockResolvedValue({
    server_id: ESRI.id,
    tools: [
      { definition: { name: "query_features" }, override: null },
      { definition: { name: "export_layer" }, override: null },
    ],
    tool_count: 2,
    hidden_count: 0,
  });
  mockGetServerOperations.mockResolvedValue({
    id: ESRI.id,
    endpoint: "http://roots-geospatial-esri:8000/mcp",
    transport: "streamable-http",
    heartbeat_enabled: true,
    heartbeat_interval_seconds: 60,
    consecutive_failures: 0,
    registered_at: null,
    total_tool_count: 5,
  });
});

// --- The surface ------------------------------------------------------------

describe("DataSourcesViewport surface", () => {
  it("renders the shared explorer under the Data Sources title", async () => {
    mockListServers.mockResolvedValue({ items: [ESRI, BARE], has_more: false });
    renderViewport();

    expect(screen.getByText("Data Sources")).toBeInTheDocument();
    expect(await screen.findByText("ESRI Feature Server")).toBeInTheDocument();
    expect(screen.getByText("srv-bare")).toBeInTheDocument();
    expect(screen.getByText("2 servers")).toBeInTheDocument();
    expect(mockListServers).toHaveBeenCalledWith(100, undefined);
  });

  it("shows each server's reachable tool count", async () => {
    renderViewport();

    expect(await screen.findByText("2 tools")).toBeInTheDocument();
  });

  it("shows a spinner while the registry loads", async () => {
    let resolve!: (value: unknown) => void;
    mockListServers.mockReturnValue(new Promise((r) => (resolve = r)));
    renderViewport();

    expect(screen.getByText("Data Sources")).toBeInTheDocument();
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(
      screen.queryByText("No MCP servers registered."),
    ).not.toBeInTheDocument();

    resolve({ items: [], has_more: false });
    expect(
      await screen.findByText("No MCP servers registered."),
    ).toBeInTheDocument();
  });

  it("shows the empty state for a genuinely empty registry", async () => {
    mockListServers.mockResolvedValue({ items: [], has_more: false });
    renderViewport();

    expect(
      await screen.findByText("No MCP servers registered."),
    ).toBeInTheDocument();
    expect(screen.getByText("0 servers")).toBeInTheDocument();
  });
});

// --- The regression this file used to enshrine -------------------------------

describe("DataSourcesViewport load failure", () => {
  it("renders an explicit error state and NOT the empty state", async () => {
    mockListServers.mockRejectedValue(new Error("gateway down"));
    renderViewport();

    expect(
      await screen.findByText("Could not load the MCP registry"),
    ).toBeInTheDocument();
    expect(screen.getByText("gateway down")).toBeInTheDocument();
    expect(
      screen.queryByText("No MCP servers registered."),
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId("lucide-loader2")).not.toBeInTheDocument();
  });

  it("makes no claim about how many servers exist when the read failed", async () => {
    mockListServers.mockRejectedValue(new Error("403 Forbidden"));
    renderViewport();

    expect(await screen.findByText("403 Forbidden")).toBeInTheDocument();
    expect(screen.queryByText("0 servers")).not.toBeInTheDocument();
  });
});

// --- Capability, not surface, decides the facets -----------------------------

describe("DataSourcesViewport facets", () => {
  it("gives a workspace member the tools facet with no tab bar", async () => {
    const user = userEvent.setup();
    renderViewport();

    await user.click(await screen.findByText("ESRI Feature Server"));

    expect(await screen.findByText("query_features")).toBeInTheDocument();
    // One facet, so no tab bar at all — not a bar with a single tab.
    expect(
      screen.queryByRole("button", { name: "tools" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "operations" }),
    ).not.toBeInTheDocument();
    expect(mockGetServerOperations).not.toHaveBeenCalled();
  });

  it("gives an operator the operations facet in this viewport too, not only /admin", async () => {
    mockRole = "admin";
    const user = userEvent.setup();
    renderViewport();

    await user.click(await screen.findByText("ESRI Feature Server"));
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(
      await screen.findByText("http://roots-geospatial-esri:8000/mcp"),
    ).toBeInTheDocument();
    expect(mockGetServerOperations).toHaveBeenCalledWith("srv-esri");
  });
});

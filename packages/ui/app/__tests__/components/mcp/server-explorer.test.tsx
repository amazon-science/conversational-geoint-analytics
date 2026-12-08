/**
 * ServerExplorer contract (components/mcp/server-explorer.tsx)
 *
 * ONE component for the MCP registry, rendered by both the data-sources
 * viewport and /admin. What differs between callers is not the component but
 * the *facets* it offers, computed once from capability predicates:
 * everyone gets "tools"; `can('platform:admin')` adds "operations". So no row
 * below asks who the caller is.
 *
 * Nothing here is a security boundary — Xylem gates every route independently.
 * This is the affordance layer over one, so the contract is about what is
 * OFFERED, and the tests assert absence as carefully as presence.
 *
 * Inventory (any workspace member):
 *  - One row per server: name (falling back to id), the caller's reachable
 *    tool_count with correct pluralisation, and a health pill. The header
 *    counts servers.
 *  - Loading -> spinner, and no count (a count of 0 while loading reads as an
 *    empty registry).
 *  - Empty -> "No MCP servers registered."
 *  - FAILURE -> an explicit error state: "Could not load the MCP registry" plus
 *    the error's message, and NOT the empty state. This used to resolve to [],
 *    so a 403 or a Xylem outage was indistinguishable from an empty registry.
 *    That was a bug; this is the regression guard.
 *  - A registry that outgrew one page offers "Load more", which fetches the
 *    next cursor page and appends it — never a prefix that looks complete.
 *
 * Registry facets (the explorer header):
 *  - "servers" always; "audit" only for `can('platform:admin')`. A member sees
 *    no tab bar at all and the audit endpoint is never requested for them.
 *  - The audit facet renders GET /gateway/tools/audit/unscoped as a summary
 *    line plus one row per server.
 *
 * Facets:
 *  - A member has one facet, so NO facet tab bar is rendered — a single tab is
 *    chrome that decides nothing.
 *  - A member's explorer never requests operational detail. The route is
 *    platform-admin only; asking would earn a 403 on a surface that had no
 *    business asking.
 *  - An operator gets both tabs and can switch to operations, which shows the
 *    endpoint, transport, heartbeat, failure count, registration time and the
 *    TRUE tool total across every scope — the fields deliberately absent from
 *    the contract projection.
 *  - Refresh re-introspects that server. Unregister is two-step: the first
 *    click only reveals Confirm/Cancel.
 *
 * Curation (tool rows):
 *  - Controls appear for an operator and NOT for a member.
 *  - Edit opens an inline two-column editor: the introspected original beside
 *    the effective, editable values. Its PUT body REPLACES the override
 *    document, so `hidden` is re-sent on every save, a field the operator did
 *    not touch re-sends its existing override verbatim (saving one field must
 *    not revert another — deliberate blanks, empty capability lists and pins
 *    survive), and an emptied field is ABSENT from the body (absence falls
 *    back to the advertised value; "" would deliberately blank it —
 *    heartwood's merge semantics).
 *  - The Hide/Show toggle sends the same replacing PUT, so it carries every
 *    curated field forward: hiding a tool must not un-edit it, the mirror of
 *    the editor's "editing must not un-hide".
 *  - They appear on every server: overriding a *definition* works on an
 *    introspected server, which every registered server is.
 *  - A row shows the EFFECTIVE description, and when curation changed it, the
 *    "Server advertises:" original as well — that is how an operator sees what
 *    changed in order to change it back. No difference, no line.
 *  - A withheld tool is marked "hidden"; a curated-but-visible one "curated".
 *  - Withheld tools are COUNTED for a member rather than silently omitted: a
 *    shorter list with no explanation makes an agent's refusal undiagnosable.
 *
 * Boundaries mocked: the gateway client (network) and the auth session (which
 * is what usePermissions resolves capability from). The registry hooks and
 * react-query are real, so the wiring from capability to request is exercised.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@fangorn/core";

// --- Boundary mocks ---------------------------------------------------------

const mockListServers = jest.fn();
const mockListServerTools = jest.fn();
const mockGetServerOperations = jest.fn();
const mockRefreshServer = jest.fn();
const mockUnregisterServer = jest.fn();
const mockPutToolOverride = jest.fn();
const mockDeleteToolOverride = jest.fn();
const mockGetUnscopedToolsAudit = jest.fn();
const mockGetToolSettings = jest.fn();
const mockUpdateToolSettings = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    gateway: {
      listServers: (...args: unknown[]) => mockListServers(...args),
      listServerTools: (...args: unknown[]) => mockListServerTools(...args),
      getServerOperations: (...args: unknown[]) =>
        mockGetServerOperations(...args),
      refreshServer: (...args: unknown[]) => mockRefreshServer(...args),
      unregisterServer: (...args: unknown[]) => mockUnregisterServer(...args),
      putToolOverride: (...args: unknown[]) => mockPutToolOverride(...args),
      deleteToolOverride: (...args: unknown[]) =>
        mockDeleteToolOverride(...args),
      getUnscopedToolsAudit: (...args: unknown[]) =>
        mockGetUnscopedToolsAudit(...args),
    },
    entmoot: {
      getToolSettings: (...args: unknown[]) => mockGetToolSettings(...args),
      updateToolSettings: (...args: unknown[]) =>
        mockUpdateToolSettings(...args),
    },
  }),
}));

// The session boundary. usePermissions -> useUserProfile -> useAuth, so `role`
// here is the only thing that grants the operations facet and curation.
let mockRole = "user";
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: {
      id: "u-1",
      name: "Jane Doe",
      email: "jane@example.com",
      role: mockRole,
    },
    isAuthenticated: true,
    isLoading: false,
    logout: jest.fn(),
  }),
}));

import {
  ServerExplorer,
  ServerExplorerViewport,
} from "@/components/mcp/server-explorer";

// --- Fixtures ---------------------------------------------------------------

/** The contract projection — no endpoint, metadata or heartbeat fields. */
const ESRI = {
  id: "roots-geospatial-esri-1",
  name: "ESRI",
  transport: "streamable-http",
  tool_group: null,
  health_status: "healthy",
  last_seen: "2026-08-20T10:00:00Z",
  tool_count: 2,
};

/** No name, so the row must fall back to the id. One tool, so singular. */
const GEO = {
  id: "geospatial",
  name: "",
  transport: "streamable-http",
  tool_group: "spatial",
  health_status: "degraded",
  last_seen: null,
  tool_count: 1,
};

/** What a member sees: effective definitions, no override, no original. */
const MEMBER_TOOLS = {
  server_id: "roots-geospatial-esri-1",
  tools: [
    {
      definition: {
        name: "query_features",
        description: "Query features in a layer",
        input_schema: { type: "object", properties: { where: {} } },
      },
      override: null,
      introspected: null,
      curatable_by_me: false,
    },
    {
      definition: { name: "export_layer", description: "Export a layer" },
      override: null,
      introspected: null,
      curatable_by_me: false,
    },
  ],
  tool_count: 2,
  hidden_count: 0,
};

/** What an operator sees: the override and the advertised original as well. */
const OPERATOR_TOOLS = {
  server_id: "roots-geospatial-esri-1",
  tools: [
    {
      definition: {
        name: "query_features",
        description: "Query a feature layer by attribute",
      },
      override: {
        hidden: false,
        description: "Query a feature layer by attribute",
        updated_by: "duncan",
      },
      introspected: {
        name: "query_features",
        description: "Runs a query. See the ArcGIS REST docs.",
      },
      curatable_by_me: true,
    },
    {
      definition: { name: "delete_layer", description: "Deletes a layer" },
      override: { hidden: true, updated_by: "duncan" },
      introspected: { name: "delete_layer", description: "Deletes a layer" },
      curatable_by_me: true,
    },
    {
      definition: { name: "export_layer", description: "Export a layer" },
      override: null,
      introspected: { name: "export_layer", description: "Export a layer" },
      curatable_by_me: true,
    },
  ],
  tool_count: 3,
  hidden_count: 0,
};

const OPERATIONS = {
  id: "roots-geospatial-esri-1",
  endpoint: "http://roots-geospatial-esri:8000/mcp",
  transport: "streamable-http",
  heartbeat_enabled: true,
  heartbeat_interval_seconds: 60,
  consecutive_failures: 3,
  registered_at: null,
  metadata: { chart: "fangorn" },
  total_tool_count: 14,
};

/** Platform tool controls: no stored limits (defaults apply), revision 5. */
const TOOL_SETTINGS = {
  rate_limit: { calls_per_minute: 100000 },
  server_rate_limits: {} as Record<string, number>,
  tool_rate_limits: {} as Record<string, number>,
  rate_limit_defaults: { tool: 400, server: 100000 },
  revision: 5,
  updated_at: null,
  updated_by: null,
};

const STALE_REVISION = JSON.stringify({
  message: "Expected revision 5 but store is at 6",
  expected_revision: 5,
  current_revision: 6,
});

function renderExplorer(
  props: { title?: string } = {},
  // gcTime 0 collects an unmounted facet's cache immediately, which is the
  // isolation most tests want. The refresh-diff test needs the app's real
  // behavior — a switched-away tools facet stays cached — so it passes
  // Infinity.
  { gcTime = 0 }: { gcTime?: number } = {},
) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ServerExplorer {...props} />
    </QueryClientProvider>,
  );
}

/** Expands a server row by clicking its title. */
async function expandServer(
  user: ReturnType<typeof userEvent.setup>,
  label: string,
) {
  await user.click(await screen.findByText(label));
}

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = "user";
  mockListServers.mockResolvedValue({ items: [ESRI], next_cursor: null, has_more: false });
  mockListServerTools.mockResolvedValue(MEMBER_TOOLS);
  mockGetServerOperations.mockResolvedValue(OPERATIONS);
  mockRefreshServer.mockResolvedValue({
    server_id: ESRI.id,
    tools: [],
    tool_count: 2,
  });
  mockUnregisterServer.mockResolvedValue({ status: "unregistered" });
  mockPutToolOverride.mockResolvedValue({ definition: { name: "x" } });
  mockDeleteToolOverride.mockResolvedValue({ definition: { name: "x" } });
  mockGetUnscopedToolsAudit.mockResolvedValue({
    total_tools: 40,
    unscoped_count: 3,
    by_server: { "roots-geospatial-esri-1": ["a", "b"], geo: ["c"] },
  });
  mockGetToolSettings.mockResolvedValue(TOOL_SETTINGS);
  mockUpdateToolSettings.mockResolvedValue({ ...TOOL_SETTINGS, revision: 6 });
});

// --- Inventory --------------------------------------------------------------

describe("ServerExplorer inventory", () => {
  it("renders a row per server with its reachable tool count and health", async () => {
    mockListServers.mockResolvedValue({ items: [ESRI, GEO], next_cursor: null, has_more: false });
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    expect(screen.getByText("2 tools")).toBeInTheDocument();
    expect(screen.getByText("healthy")).toBeInTheDocument();
    expect(screen.getByText("2 servers")).toBeInTheDocument();
  });

  it("falls back to the server id when the registry holds no name, and singularises one tool", async () => {
    mockListServers.mockResolvedValue({ items: [GEO], next_cursor: null, has_more: false });
    renderExplorer();

    expect(await screen.findByText("geospatial")).toBeInTheDocument();
    expect(screen.getByText("1 tool")).toBeInTheDocument();
    expect(screen.queryByText("1 tools")).not.toBeInTheDocument();
    expect(screen.getByText("degraded")).toBeInTheDocument();
  });

  it("still renders a health status the UI does not recognise", async () => {
    // Xylem owns the enum; a value this build has no style for must still be
    // reported rather than dropped, or a new status would render as nothing.
    mockListServers.mockResolvedValue({
      items: [{ ...ESRI, health_status: "starting" }],
      next_cursor: null, has_more: false,
    });
    renderExplorer();

    expect(await screen.findByText("starting")).toBeInTheDocument();
  });

  it("uses the caller's title, defaulting to the registry's own name", async () => {
    renderExplorer();
    expect(await screen.findByText("MCP servers")).toBeInTheDocument();
  });

  it("shows a spinner and no count while the inventory loads", async () => {
    let resolve!: (value: unknown) => void;
    mockListServers.mockReturnValue(new Promise((r) => (resolve = r)));
    renderExplorer();

    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(screen.queryByText(/\d+ servers?$/)).not.toBeInTheDocument();
    expect(
      screen.queryByText("No MCP servers registered."),
    ).not.toBeInTheDocument();

    resolve({ items: [], next_cursor: null, has_more: false });
    expect(
      await screen.findByText("No MCP servers registered."),
    ).toBeInTheDocument();
  });

  it("shows the empty state for a genuinely empty registry", async () => {
    mockListServers.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
    renderExplorer();

    expect(
      await screen.findByText("No MCP servers registered."),
    ).toBeInTheDocument();
    expect(screen.getByText("0 servers")).toBeInTheDocument();
    expect(
      screen.queryByText("Could not load the MCP registry"),
    ).not.toBeInTheDocument();
  });

  it("surfaces a load failure as an error state, NOT as an empty registry", async () => {
    // Regression guard. The old viewport query swallowed this into [], so a 403
    // or a dead Xylem read as "nothing is registered".
    mockListServers.mockRejectedValue(new Error("503 Gateway unreachable"));
    renderExplorer();

    expect(
      await screen.findByText("Could not load the MCP registry"),
    ).toBeInTheDocument();
    expect(screen.getByText("503 Gateway unreachable")).toBeInTheDocument();
    expect(
      screen.queryByText("No MCP servers registered."),
    ).not.toBeInTheDocument();
    // No count either — a count is a claim about the registry we cannot make.
    expect(screen.queryByText("0 servers")).not.toBeInTheDocument();
    expect(screen.queryByTestId("lucide-loader2")).not.toBeInTheDocument();
  });

  it("offers Load more when the registry outgrew one page", async () => {
    mockListServers.mockResolvedValue({
      items: [ESRI, GEO],
      next_cursor: "c1",
      has_more: true,
    });
    renderExplorer();

    // The copy names only the count it actually knows — how many it is
    // showing.
    expect(
      await screen.findByRole("button", { name: /Load more \(2 shown\)/ }),
    ).toBeInTheDocument();
  });

  it("does not offer further pages when the registry fits", async () => {
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Load more/ }),
    ).not.toBeInTheDocument();
  });

  it("appends the next cursor page on Load more and retires the button at the end", async () => {
    mockListServers
      .mockResolvedValueOnce({ items: [ESRI], next_cursor: "c1", has_more: true })
      .mockResolvedValueOnce({ items: [GEO], next_cursor: null, has_more: false });
    const user = userEvent.setup();
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    expect(mockListServers).toHaveBeenCalledWith(100, undefined);

    await user.click(
      screen.getByRole("button", { name: /Load more \(1 shown\)/ }),
    );

    // Appended, not replaced: both pages' rows render together.
    expect(await screen.findByText("geospatial")).toBeInTheDocument();
    expect(screen.getByText("ESRI")).toBeInTheDocument();
    expect(mockListServers).toHaveBeenLastCalledWith(100, "c1");
    expect(screen.getByText("2 servers")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Load more/ }),
    ).not.toBeInTheDocument();
  });
});

// --- A workspace member -----------------------------------------------------

describe("ServerExplorer for a workspace member", () => {
  it("expands a server to its tools with no facet tab bar", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(await screen.findByText("query_features")).toBeInTheDocument();
    expect(screen.getByText("export_layer")).toBeInTheDocument();
    // One facet, so no tabs: a single tab is chrome that decides nothing.
    expect(
      screen.queryByRole("button", { name: "tools" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "operations" }),
    ).not.toBeInTheDocument();
  });

  it("keeps its tools collapsed until the server is expanded", async () => {
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    expect(screen.queryByText("query_features")).not.toBeInTheDocument();
    expect(mockListServerTools).not.toHaveBeenCalled();
  });

  it("never requests operational detail", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await screen.findByText("query_features");

    // The route is platform-admin only; a member asking would earn a 403.
    expect(mockGetServerOperations).not.toHaveBeenCalled();
    expect(screen.queryByText("Endpoint")).not.toBeInTheDocument();
  });

  it("offers no curation controls", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(screen.getByText("Query features in a layer")).toBeInTheDocument();
    expect(screen.queryByText("Hide from agents")).not.toBeInTheDocument();
    expect(screen.queryByText("Show to agents")).not.toBeInTheDocument();
    expect(screen.queryByText("Reset")).not.toBeInTheDocument();
    expect(screen.queryByText("Edit")).not.toBeInTheDocument();
  });

  it("counts the tools an operator withheld instead of shortening the list silently", async () => {
    mockListServerTools.mockResolvedValue({ ...MEMBER_TOOLS, hidden_count: 3 });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(await screen.findByText("query_features")).toBeInTheDocument();
    expect(
      screen.getByText(/3 tools withheld by an operator/),
    ).toBeInTheDocument();
  });

  it("singularises a single withheld tool", async () => {
    mockListServerTools.mockResolvedValue({ ...MEMBER_TOOLS, hidden_count: 1 });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(
      await screen.findByText(/1 tool withheld by an operator/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/1 tools withheld/)).not.toBeInTheDocument();
  });

  it("distinguishes a server with no tools from one whose tools are all withheld", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [],
      tool_count: 0,
      hidden_count: 2,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(
      await screen.findByText(/No tools visible to you\./),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/2 withheld by an operator/),
    ).toBeInTheDocument();
  });

  it("reports a genuinely empty tool set plainly", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [],
      tool_count: 0,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(await screen.findByText("No tools.")).toBeInTheDocument();
    expect(screen.queryByText(/withheld/)).not.toBeInTheDocument();
  });

  it("surfaces a tools-facet failure on the expanded server", async () => {
    mockListServerTools.mockRejectedValue(new Error("503 Server unreachable"));
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(
      await screen.findByText("503 Server unreachable"),
    ).toBeInTheDocument();
  });

  it("collapses a server again on a second click", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    expect(await screen.findByText("query_features")).toBeInTheDocument();

    await user.click(screen.getByText("ESRI"));

    expect(screen.queryByText("query_features")).not.toBeInTheDocument();
  });

  it("expands one server without expanding the others", async () => {
    mockListServers.mockResolvedValue({ items: [ESRI, GEO], next_cursor: null, has_more: false });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await screen.findByText("query_features");

    expect(mockListServerTools).toHaveBeenCalledTimes(1);
    expect(mockListServerTools).toHaveBeenCalledWith("roots-geospatial-esri-1");
  });
});

// --- A platform admin -------------------------------------------------------

describe("ServerExplorer for a platform admin", () => {
  beforeEach(() => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
  });

  it("offers both facets", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");

    expect(
      await screen.findByRole("button", { name: "tools" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "operations" }),
    ).toBeInTheDocument();
  });

  it("opens on the tools facet, so operational detail is not fetched unasked", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await screen.findByText("query_features");

    expect(mockGetServerOperations).not.toHaveBeenCalled();
  });

  it("shows the operational detail the contract projection withholds", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(mockGetServerOperations).toHaveBeenCalledWith("roots-geospatial-esri-1");
    expect(
      await screen.findByText("http://roots-geospatial-esri:8000/mcp"),
    ).toBeInTheDocument();
    expect(screen.getByText("Endpoint")).toBeInTheDocument();
    expect(screen.getByText("every 60s")).toBeInTheDocument();
    expect(screen.getByText("Failures")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
    // The TRUE total across every scope, not the caller's reachable count.
    expect(screen.getByText("Tools (all scopes)")).toBeInTheDocument();
    expect(screen.getByText("14")).toBeInTheDocument();
    expect(screen.getByText("never")).toBeInTheDocument();
    expect(screen.getByText("Metadata")).toBeInTheDocument();
  });

  it("shows when a server was registered", async () => {
    mockGetServerOperations.mockResolvedValue({
      ...OPERATIONS,
      registered_at: "2026-08-20T10:00:00Z",
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    const localised = new Date("2026-08-20T10:00:00Z").toLocaleString();
    expect(await screen.findByText(localised)).toBeInTheDocument();
    expect(screen.queryByText("never")).not.toBeInTheDocument();
  });

  it("shows a timestamp it cannot parse verbatim rather than as Invalid Date", async () => {
    mockGetServerOperations.mockResolvedValue({
      ...OPERATIONS,
      registered_at: "whenever",
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(await screen.findByText("whenever")).toBeInTheDocument();
    expect(screen.queryByText(/Invalid Date/)).not.toBeInTheDocument();
  });

  it("offers no unregister for a chart-declared server", async () => {
    // register-servers.sh upserts every declared server on each deploy and
    // prunes rows it does not declare, so an unregister here succeeds and is
    // then silently reversed — leaving the operator believing they removed
    // something. The affordance has to be absent, not merely warned about.
    mockGetServerOperations.mockResolvedValue({
      ...OPERATIONS,
      declaratively_managed: true,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(
      await screen.findByText(/Declared by the Helm chart/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /unregister/i }),
    ).not.toBeInTheDocument();
    // Refresh is still offered: re-reading a declared server's tools is not a
    // change the chart would undo.
    expect(screen.getByRole("button", { name: /refresh/i })).toBeInTheDocument();
  });

  it("still offers unregister for an API-registered server", async () => {
    // The flag must gate the affordance, not remove it for everyone: a server
    // an operator registered through the API is theirs to remove.
    mockGetServerOperations.mockResolvedValue({
      ...OPERATIONS,
      declaratively_managed: false,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(
      await screen.findByRole("button", { name: /unregister/i }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/Declared by the Helm chart/i),
    ).not.toBeInTheDocument();
  });

  it("disables the refresh control while a refresh is in flight", async () => {
    mockRefreshServer.mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(await screen.findByRole("button", { name: /refresh/i }));

    // Not double-fireable: re-introspection is not free.
    expect(screen.getByRole("button", { name: /refresh/i })).toBeDisabled();
    expect(mockRefreshServer).toHaveBeenCalledTimes(1);
  });

  it("reports an unregister in progress and cannot be fired twice", async () => {
    mockUnregisterServer.mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(
      await screen.findByRole("button", { name: /unregister/i }),
    );
    await user.click(screen.getByRole("button", { name: "Confirm remove" }));

    const pending = screen.getByRole("button", { name: "Removing..." });
    expect(pending).toBeDisabled();
    await user.click(pending);
    expect(mockUnregisterServer).toHaveBeenCalledTimes(1);
  });

  it("reports a disabled heartbeat rather than an interval", async () => {
    mockGetServerOperations.mockResolvedValue({
      ...OPERATIONS,
      heartbeat_enabled: false,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(await screen.findByText("disabled")).toBeInTheDocument();
    expect(screen.queryByText("every 60s")).not.toBeInTheDocument();
  });

  it("switches back to the tools facet", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    expect(await screen.findByText("Endpoint")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "tools" }));

    expect(await screen.findByText("query_features")).toBeInTheDocument();
    expect(screen.queryByText("Endpoint")).not.toBeInTheDocument();
  });

  it("re-introspects one server from its operations facet", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(await screen.findByRole("button", { name: /refresh/i }));

    expect(mockRefreshServer).toHaveBeenCalledWith("roots-geospatial-esri-1");
  });

  it("requires a second, explicit click to unregister a server", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(
      await screen.findByRole("button", { name: /unregister/i }),
    );

    // The first click only arms the action.
    expect(mockUnregisterServer).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Confirm remove" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Confirm remove" }));

    expect(mockUnregisterServer).toHaveBeenCalledWith("roots-geospatial-esri-1");
  });

  it("abandons an armed unregister on cancel", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(
      await screen.findByRole("button", { name: /unregister/i }),
    );
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(mockUnregisterServer).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: "Confirm remove" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /unregister/i }),
    ).toBeInTheDocument();
  });

  it("surfaces the message when a registry write fails", async () => {
    mockUnregisterServer.mockRejectedValue(
      new Error("Platform administrator role required"),
    );
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(
      await screen.findByRole("button", { name: /unregister/i }),
    );
    await user.click(screen.getByRole("button", { name: "Confirm remove" }));

    expect(
      await screen.findByText("Platform administrator role required"),
    ).toBeInTheDocument();
  });

  it("surfaces an operations-facet failure instead of an empty panel", async () => {
    mockGetServerOperations.mockRejectedValue(new Error("403 Forbidden"));
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));

    expect(await screen.findByText("403 Forbidden")).toBeInTheDocument();
  });
});

// --- Curation ---------------------------------------------------------------

describe("ServerExplorer curation", () => {
  beforeEach(() => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
  });

  it("offers curation on an introspected server", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("export_layer"));

    expect(screen.getByText("Hide from agents")).toBeInTheDocument();
  });

  it("withholds a tool from agents", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("export_layer"));
    await user.click(screen.getByText("Hide from agents"));

    expect(mockPutToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "export_layer",
      { hidden: true },
    );
  });

  it("offers to restore an already-withheld tool", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("delete_layer"));

    expect(screen.getByText("Show to agents")).toBeInTheDocument();
    await user.click(screen.getByText("Show to agents"));

    expect(mockPutToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "delete_layer",
      { hidden: false },
    );
  });

  it("reverts a curated tool to exactly what the server advertises", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));
    await user.click(screen.getByText("Reset"));

    expect(mockDeleteToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "query_features",
    );
  });

  it("leaves the curation Reset the only button a substring match on 'Reset' finds", async () => {
    // tests/e2e/mcp-tool-curation.spec.ts locates it with { name: 'Reset' }, which
    // matches by substring — a rate-limit button named "Reset to default" made it
    // ambiguous. The limit controls must stay visible alongside it.
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(screen.getAllByRole("button", { name: /Reset/i })).toHaveLength(1);
    expect(
      screen.getAllByRole("button", { name: "Use default" }).length,
    ).toBeGreaterThan(0);
  });

  it("offers no reset for a tool that was never curated", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("export_layer"));

    expect(screen.getByText("Hide from agents")).toBeInTheDocument();
    expect(screen.queryByText("Reset")).not.toBeInTheDocument();
  });

  it("carries curation forward when hiding a curated tool — hiding must not un-edit", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));
    await user.click(screen.getByText("Hide from agents"));

    // The PUT replaces the whole override document, so the toggle re-sends the
    // curated description; sending { hidden } alone would revert the wording.
    expect(mockPutToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "query_features",
      { hidden: true, description: "Query a feature layer by attribute" },
    );
  });

  it("carries every curated field forward when un-hiding", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "curated_hidden", description: "Curated" },
          override: {
            hidden: true,
            title: "Curated title",
            description: "Curated",
            input_schema: { type: "object" },
            capabilities: ["read"],
            updated_by: "duncan",
          },
          introspected: { name: "curated_hidden", description: "Original" },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("curated_hidden"));
    await user.click(screen.getByText("Show to agents"));

    expect(mockPutToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "curated_hidden",
      {
        hidden: false,
        title: "Curated title",
        description: "Curated",
        input_schema: { type: "object" },
        capabilities: ["read"],
      },
    );
  });

  it("surfaces a curation failure on the row it belongs to", async () => {
    mockPutToolOverride.mockRejectedValue(
      new Error("write scope required in workspace ws-1"),
    );
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("export_layer"));
    await user.click(screen.getByText("Hide from agents"));

    expect(
      await screen.findByText("write scope required in workspace ws-1"),
    ).toBeInTheDocument();
  });
});

// --- Override editor ---------------------------------------------------------

describe("ServerExplorer override editor", () => {
  beforeEach(() => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
  });

  /** Expands ESRI, expands a tool row, and opens its editor. */
  async function openEditor(
    user: ReturnType<typeof userEvent.setup>,
    toolName: string,
  ) {
    await expandServer(user, "ESRI");
    await user.click(await screen.findByText(toolName));
    await user.click(screen.getByRole("button", { name: "Edit" }));
  }

  it("offers Edit on a curatable row", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
  });

  it("shows the advertised original beside the editable effective value", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");

    // Left column: what the server advertises, read-only.
    expect(screen.getByText("Server advertises")).toBeInTheDocument();
    expect(
      screen.getAllByText(/Runs a query\. See the ArcGIS REST docs\./).length,
    ).toBeGreaterThan(0);
    // Right column: seeded from the effective (override-merged) value.
    expect(screen.getByLabelText("Effective description")).toHaveValue(
      "Query a feature layer by attribute",
    );
  });

  it("sends the full document with untouched and emptied keys ABSENT", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");

    const description = screen.getByLabelText("Effective description");
    await user.clear(description);
    await user.type(description, "Curated wording for agents");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const [serverId, toolName, body] = mockPutToolOverride.mock.calls[0];
    expect(serverId).toBe("roots-geospatial-esri-1");
    expect(toolName).toBe("query_features");
    // The empty-string-vs-absent-key pin: keys not curated are ABSENT, not "".
    // (toHaveBeenCalledWith treats undefined props as equal, so assert keys.)
    expect(Object.keys(body).sort()).toEqual(["description", "hidden"]);
    expect(body).toEqual({
      hidden: false,
      description: "Curated wording for agents",
    });
  });

  it("omits a previously-overridden field once emptied, falling back to introspected", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");

    await user.clear(screen.getByLabelText("Effective description"));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(Object.keys(body)).toEqual(["hidden"]);
  });

  it("preserves hidden across an edit — a reworded description must not un-hide", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "delete_layer");

    const description = screen.getByLabelText("Effective description");
    await user.clear(description);
    await user.type(description, "Deletes a layer permanently");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body.hidden).toBe(true);
    expect(Object.keys(body).sort()).toEqual(["description", "hidden"]);
  });

  it("re-sends an untouched override verbatim — saving one field must not revert another", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");

    // Only the title changes; the description override (a pin distinct from
    // the introspected wording) is untouched and must survive the replacing
    // PUT.
    await user.type(screen.getByLabelText("Effective title"), "Query tool");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body).toEqual({
      hidden: false,
      title: "Query tool",
      description: "Query a feature layer by attribute",
    });
  });

  it("preserves a deliberate blank and an empty capability list across an unrelated save", async () => {
    // description: "" is a meaningful override state — distinct from absent —
    // that the editor cannot create but must not destroy; capabilities: []
    // (authorable via the all-off suite) must likewise ride along untouched.
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "blanked", description: "" },
          override: {
            hidden: false,
            description: "",
            capabilities: [],
            updated_by: "duncan",
          },
          introspected: {
            name: "blanked",
            description: "Misleading upstream wording",
            capabilities: ["write"],
          },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "blanked");

    await user.type(screen.getByLabelText("Effective title"), "Blanked tool");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body).toEqual({
      hidden: false,
      title: "Blanked tool",
      description: "",
      capabilities: [],
    });
  });

  it("preserves an override pinned to today's introspected value across an unrelated save", async () => {
    // Reachable after upstream adopts the curated wording and an admin
    // refreshes: the pin now equals the introspected value, but it is still an
    // override and an unrelated edit must not silently drop it.
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "pinned", description: "Adopted wording" },
          override: { hidden: false, description: "Adopted wording" },
          introspected: { name: "pinned", description: "Adopted wording" },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "pinned");

    await user.type(screen.getByLabelText("Effective title"), "Pinned tool");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body).toEqual({
      hidden: false,
      title: "Pinned tool",
      description: "Adopted wording",
    });
  });

  it("shows the input schema read-only — the editor cannot author a schema override", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");

    const schema = screen.getByLabelText("Effective input schema");
    // A <pre>, not a form control: there is no way to type into it.
    expect(schema.tagName).toBe("PRE");

    // And a save with no other changes never invents a schema key.
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body).not.toHaveProperty("input_schema");
  });

  it("re-sends an existing schema override verbatim across an unrelated save", async () => {
    // A schema override is API-expressible but not authorable here; the
    // replacing PUT must still carry it or an unrelated edit would revert the
    // tool to its introspected schema.
    const pinnedSchema = { type: "object", properties: { q: { type: "string" } } };
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "schema_pinned", description: "Pinned" },
          override: { hidden: false, input_schema: pinnedSchema },
          introspected: { name: "schema_pinned", description: "Pinned" },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "schema_pinned");

    await user.type(screen.getByLabelText("Effective title"), "Renamed");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body.input_schema).toEqual(pinnedSchema);
  });

  it("labels each editable field", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");

    for (const label of ["Title", "Description", "Capabilities"]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByText("Input schema (read-only)")).toBeInTheDocument();
  });

  it("offers capabilities as the MCP annotation suite, seeded from the effective value", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "annotated", description: "Annotated" },
          override: null,
          introspected: {
            name: "annotated",
            description: "Annotated",
            capabilities: ["read-only", "idempotent"],
          },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "annotated");

    expect(screen.getByRole("checkbox", { name: /Read-only/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Idempotent/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Safe/ })).not.toBeChecked();
  });

  it("sends the checked suite in canonical order when it differs from introspected", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "annotated", description: "Annotated" },
          override: null,
          introspected: {
            name: "annotated",
            description: "Annotated",
            capabilities: ["read-only"],
          },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "annotated");

    // Check idempotent then safe — the body must still come out in
    // heartwood's to_capabilities order, not click order.
    await user.click(screen.getByRole("checkbox", { name: /Idempotent/ }));
    await user.click(screen.getByRole("checkbox", { name: /Safe/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body.capabilities).toEqual(["read-only", "safe", "idempotent"]);
  });

  it("an all-off suite is a deliberate empty list, not a fallback to introspected", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "annotated", description: "Annotated" },
          override: null,
          introspected: {
            name: "annotated",
            description: "Annotated",
            capabilities: ["read-only"],
          },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "annotated");

    await user.click(screen.getByRole("checkbox", { name: /Read-only/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body.capabilities).toEqual([]);
  });

  it("keeps a tag outside the MCP vocabulary across a suite edit", async () => {
    // API-expressible but not authorable here — toggling a known tag must not
    // drop it from the replacing PUT.
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "tagged", description: "Tagged" },
          override: {
            hidden: false,
            capabilities: ["read-only", "geo-exotic"],
          },
          introspected: {
            name: "tagged",
            description: "Tagged",
            capabilities: ["read-only"],
          },
          curatable_by_me: true,
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "tagged");

    expect(screen.getByText(/geo-exotic/)).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /Idempotent/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body.capabilities).toEqual(["read-only", "idempotent", "geo-exotic"]);
  });

  it("closes on Cancel without any mutation", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await openEditor(user, "query_features");
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByText("Server advertises")).not.toBeInTheDocument();
    expect(mockPutToolOverride).not.toHaveBeenCalled();
  });
});

// --- Registry facets ----------------------------------------------------------

describe("ServerExplorer registry facets", () => {
  it("renders no tab bar for a member and never requests the audit", async () => {
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "servers" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "audit" }),
    ).not.toBeInTheDocument();
    expect(mockGetUnscopedToolsAudit).not.toHaveBeenCalled();
  });

  it("offers the audit facet to an operator and renders the per-server table", async () => {
    mockRole = "admin";
    const user = userEvent.setup();
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "audit" }));

    expect(
      await screen.findByText("3 of 40 tools unscoped"),
    ).toBeInTheDocument();
    expect(screen.getByText("roots-geospatial-esri-1")).toBeInTheDocument();
    expect(screen.getByText("a, b")).toBeInTheDocument();
    expect(screen.getByText("geo")).toBeInTheDocument();
    expect(screen.getByText("c")).toBeInTheDocument();
  });
});

// --- Refresh feedback ---------------------------------------------------------

describe("ServerExplorer refresh feedback", () => {
  beforeEach(() => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
  });

  it("renders what the re-introspection added and removed", async () => {
    mockRefreshServer.mockResolvedValue({
      server_id: ESRI.id,
      tools: [{ name: "query_features" }, { name: "new_tool" }],
      tool_count: 2,
    });
    const user = userEvent.setup();
    // The app's real cache behavior: a switched-away tools facet stays cached,
    // which is what the diff compares against.
    renderExplorer({}, { gcTime: Infinity });

    // Seed the diff baseline by loading the tools facet first.
    await expandServer(user, "ESRI");
    await screen.findByText("query_features");

    await user.click(screen.getByRole("button", { name: "operations" }));
    await user.click(await screen.findByRole("button", { name: /refresh/i }));

    expect(
      await screen.findByText(/Re-introspected: 2 tools/),
    ).toBeInTheDocument();
    expect(screen.getByText(/\+1 added: new_tool/)).toBeInTheDocument();
    expect(
      screen.getByText(/−2 removed: delete_layer, export_layer/),
    ).toBeInTheDocument();
  });

  it("claims only the count when there is no cached tool list to diff against", async () => {
    // The tools query never resolves, so the cache holds no baseline.
    mockListServerTools.mockReturnValue(new Promise(() => {}));
    mockRefreshServer.mockResolvedValue({
      server_id: ESRI.id,
      tools: [{ name: "query_features" }],
      tool_count: 1,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByRole("button", { name: "operations" }));
    await user.click(await screen.findByRole("button", { name: /refresh/i }));

    expect(
      await screen.findByText(/Re-introspected: 1 tool/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/added/)).not.toBeInTheDocument();
    expect(screen.queryByText(/removed/)).not.toBeInTheDocument();
    expect(screen.queryByText(/No tool changes/)).not.toBeInTheDocument();
  });
});

// --- Tool rows --------------------------------------------------------------

describe("ServerExplorer tool rows", () => {
  it("shows the effective description and the tool's input schema", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(screen.getByText("Query features in a layer")).toBeInTheDocument();
    expect(screen.getByText("Input schema")).toBeInTheDocument();
  });

  it("omits the schema section for a tool that declares none", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("export_layer"));

    expect(screen.getByText("Export a layer")).toBeInTheDocument();
    expect(screen.queryByText("Input schema")).not.toBeInTheDocument();
  });

  it("falls back when a tool carries no description", async () => {
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [{ definition: { name: "mystery" }, override: null }],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("mystery"));

    expect(screen.getByText("No description.")).toBeInTheDocument();
  });

  it("shows what the server advertises when curation changed the description", async () => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(
      screen.getByText("Query a feature layer by attribute"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Runs a query\. See the ArcGIS REST docs\./),
    ).toBeInTheDocument();
    expect(screen.getByText("Server advertises:")).toBeInTheDocument();
  });

  it("omits the advertised line when curation did not change the description", async () => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("export_layer"));

    expect(screen.getByText("Export a layer")).toBeInTheDocument();
    expect(screen.queryByText("Server advertises:")).not.toBeInTheDocument();
  });

  it("omits the advertised line for a member, who is shown no original", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(screen.queryByText("Server advertises:")).not.toBeInTheDocument();
  });

  it("marks a withheld tool hidden and a curated-but-visible tool curated", async () => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await screen.findByText("delete_layer");

    expect(screen.getByText("hidden")).toBeInTheDocument();
    expect(screen.getByText("curated")).toBeInTheDocument();
  });

  it("attributes a curation to whoever made it, or to an operator when unrecorded", async () => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "named", description: "d" },
          override: { hidden: false, updated_by: "duncan" },
          introspected: { name: "named", description: "d" },
        },
        {
          definition: { name: "anonymous", description: "d" },
          override: { hidden: false },
          introspected: { name: "anonymous", description: "d" },
        },
      ],
      tool_count: 2,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await screen.findByText("named");

    expect(screen.getByTitle("Curated by duncan")).toBeInTheDocument();
    expect(screen.getByTitle("Curated by an operator")).toBeInTheDocument();
  });

  it("says so when curation blanked a description the server does advertise", async () => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue({
      server_id: ESRI.id,
      tools: [
        {
          definition: { name: "reworded", description: "Curated wording" },
          override: { hidden: false, description: "Curated wording" },
          // The advertised original is empty — worth stating, because a blank
          // line would read as "the server advertises the same thing".
          introspected: { name: "reworded", description: "" },
        },
      ],
      tool_count: 1,
      hidden_count: 0,
    });
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("reworded"));

    expect(screen.getByText("Server advertises:")).toBeInTheDocument();
    expect(screen.getByText("(nothing)")).toBeInTheDocument();
  });

  it("marks nothing on an untouched tool set", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await screen.findByText("query_features");

    expect(screen.queryByText("hidden")).not.toBeInTheDocument();
    expect(screen.queryByText("curated")).not.toBeInTheDocument();
  });

  it("keeps tool expansion per row", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));

    expect(screen.getByText("Query features in a layer")).toBeInTheDocument();
    expect(screen.queryByText("Export a layer")).not.toBeInTheDocument();
  });

  it("collapses a tool row again on a second click", async () => {
    const user = userEvent.setup();
    renderExplorer();

    await expandServer(user, "ESRI");
    const row = await screen.findByText("query_features");
    await user.click(row);
    expect(screen.getByText("Query features in a layer")).toBeInTheDocument();

    await user.click(row);

    await waitFor(() =>
      expect(
        screen.queryByText("Query features in a layer"),
      ).not.toBeInTheDocument(),
    );
  });
});

// --- Override document re-send -----------------------------------------------
//
// The PUT replaces the whole document, so a field the operator does not touch
// has to be re-sent verbatim or it would be dropped. These cover the "untouched
// and already overridden" branch for each field the editor owns.

describe("ServerExplorer override re-send", () => {
  const TITLED_TOOLS = {
    server_id: "roots-geospatial-esri-1",
    tools: [
      {
        definition: {
          name: "query_features",
          title: "Curated Query",
          description: "Query a feature layer by attribute",
          input_schema: { type: "object", properties: { where: {} } },
        },
        override: {
          hidden: false,
          title: "Curated Query",
          description: "Query a feature layer by attribute",
          input_schema: { type: "object", properties: { where: {} } },
          capabilities: ["read_only"],
          updated_by: "duncan",
        },
        introspected: {
          name: "query_features",
          title: "queryFeatures",
          description: "Runs a query. See the ArcGIS REST docs.",
          input_schema: { type: "object", properties: { outFields: {} } },
          capabilities: ["idempotent"],
        },
        curatable_by_me: true,
      },
    ],
    tool_count: 1,
    hidden_count: 0,
  };

  beforeEach(() => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(TITLED_TOOLS);
  });

  async function openEditor(user: ReturnType<typeof userEvent.setup>) {
    await expandServer(user, "ESRI");
    await user.click(await screen.findByText("query_features"));
    await user.click(screen.getByRole("button", { name: "Edit" }));
  }

  it("re-sends an untouched overridden title, description, schema and capabilities", async () => {
    const user = userEvent.setup();
    renderExplorer();
    await openEditor(user);

    // Save without touching anything: the whole existing document must survive.
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    expect(body).toEqual({
      hidden: false,
      title: "Curated Query",
      description: "Query a feature layer by attribute",
      input_schema: { type: "object", properties: { where: {} } },
      capabilities: ["read_only"],
    });
  });

  it("drops a title edited back to the introspected value", async () => {
    const user = userEvent.setup();
    renderExplorer();
    await openEditor(user);

    const title = screen.getByLabelText("Effective title");
    await user.clear(title);
    await user.type(title, "queryFeatures");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    const body = mockPutToolOverride.mock.calls[0][2];
    // Matching the introspected title means there is nothing to override.
    expect("title" in body).toBe(false);
  });

  it("sends a newly typed title that differs from the introspected one", async () => {
    const user = userEvent.setup();
    renderExplorer();
    await openEditor(user);

    const title = screen.getByLabelText("Effective title");
    await user.clear(title);
    await user.type(title, "Feature Query");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalled());
    expect(mockPutToolOverride.mock.calls[0][2].title).toBe("Feature Query");
  });

  it("renders the advertised input schema read-only alongside the editor", async () => {
    const user = userEvent.setup();
    renderExplorer();
    await openEditor(user);

    // The left column shows what the server advertises, not the override.
    expect(screen.getByText(/"outFields"/)).toBeInTheDocument();
  });

  it("says so when the server advertises no schema", async () => {
    mockListServerTools.mockResolvedValue({
      ...TITLED_TOOLS,
      tools: [
        {
          ...TITLED_TOOLS.tools[0],
          introspected: {
            name: "query_features",
            title: "queryFeatures",
            description: "Runs a query.",
          },
        },
      ],
    });
    const user = userEvent.setup();
    renderExplorer();
    await openEditor(user);

    expect(screen.getByText("(no schema)")).toBeInTheDocument();
  });
});

// --- Empty states and the viewport adapter ----------------------------------

describe("ServerExplorer empty states", () => {
  it("reports a re-introspection that changed nothing", async () => {
    mockRole = "admin";
    mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
    mockRefreshServer.mockResolvedValue({
      server_id: ESRI.id,
      // Byte-identical to the cached baseline: nothing added, nothing removed.
      tools: [
        { name: "query_features" },
        { name: "delete_layer" },
        { name: "export_layer" },
      ],
      tool_count: 3,
    });
    const user = userEvent.setup();
    renderExplorer({}, { gcTime: Infinity });

    await expandServer(user, "ESRI");
    await screen.findByText("query_features");
    await user.click(screen.getByRole("button", { name: "operations" }));
    await user.click(await screen.findByRole("button", { name: /refresh/i }));

    expect(await screen.findByText("No tool changes.")).toBeInTheDocument();
  });

  it("reports a clean unscoped-tools audit", async () => {
    mockRole = "admin";
    mockGetUnscopedToolsAudit.mockResolvedValue({
      total_tools: 40,
      unscoped_count: 0,
      by_server: {},
    });
    const user = userEvent.setup();
    renderExplorer();

    expect(await screen.findByText("ESRI")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "audit" }));

    expect(await screen.findByText("No unscoped tools.")).toBeInTheDocument();
  });
});

// --- Platform tool controls (per-tool and per-server rate limits) -----------

/** The Set / Clear scope of one rate-limit field, found by its input's label. */
function limitField(label: string) {
  const input = screen.getByLabelText(label);
  return { input, scope: within(input.closest("div") as HTMLElement) };
}

describe("ServerExplorer platform tool controls", () => {
  describe("as an operator", () => {
    beforeEach(() => {
      mockRole = "admin";
      mockListServerTools.mockResolvedValue(OPERATOR_TOOLS);
    });

    it("sets a tool's rate limit, changing only the tool map", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(await screen.findByText("export_layer"));
      const { input, scope } = limitField("Rate limit for export_layer");
      await user.clear(input);
      await user.type(input, "15");
      await user.click(scope.getByRole("button", { name: "Set" }));

      await waitFor(() => expect(mockUpdateToolSettings).toHaveBeenCalledTimes(1));
      const body = mockUpdateToolSettings.mock.calls[0][0];
      expect(body).toEqual({
        expected_revision: 5,
        calls_per_minute: 100000,
        tool_rate_limits: { "roots-geospatial-esri-1_export_layer": 15 },
      });
      // Omitted, so the backend keeps whatever server limits are stored.
      expect(body).not.toHaveProperty("server_rate_limits");
    });

    it("shows an explicit tool limit without the default tag, and Use default drops only that key", async () => {
      mockGetToolSettings.mockResolvedValue({
        ...TOOL_SETTINGS,
        tool_rate_limits: {
          "roots-geospatial-esri-1_export_layer": 20,
          "geospatial_buffer": 3,
        },
      });
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(await screen.findByText("export_layer"));
      expect(await screen.findByText("limit 20/min")).toBeInTheDocument();
      const { input, scope } = limitField("Rate limit for export_layer");
      expect(input).toHaveValue(20);
      expect(scope.queryByText("default")).not.toBeInTheDocument();
      await user.click(scope.getByRole("button", { name: "Use default" }));

      await waitFor(() =>
        expect(mockUpdateToolSettings).toHaveBeenCalledWith({
          expected_revision: 5,
          calls_per_minute: 100000,
          tool_rate_limits: { geospatial_buffer: 3 },
        }),
      );
    });

    it("prefills a tool with no stored limit with the default, tagged, and Reset is unavailable", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(await screen.findByText("export_layer"));
      const { input, scope } = limitField("Rate limit for export_layer");

      expect(input).toHaveValue(400);
      expect(scope.getByText("default")).toBeInTheDocument();
      expect(scope.getByText("Rate limit (calls/min per user)")).toBeInTheDocument();
      expect(scope.getByRole("button", { name: "Use default" })).toBeDisabled();
      // No explicit limit, so no row badge either.
      expect(screen.queryByText(/limit [\d,]+\/min/)).not.toBeInTheDocument();
    });

    it("lets an admin pin a value equal to the default, storing it explicitly", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(await screen.findByText("export_layer"));
      const { scope } = limitField("Rate limit for export_layer");
      await user.click(scope.getByRole("button", { name: "Set" }));

      await waitFor(() =>
        expect(mockUpdateToolSettings).toHaveBeenCalledWith({
          expected_revision: 5,
          calls_per_minute: 100000,
          tool_rate_limits: { "roots-geospatial-esri-1_export_layer": 400 },
        }),
      );
    });

    it("never sends the read-only defaults back", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      const { scope } = limitField("Rate limit for server roots-geospatial-esri-1");
      await user.click(scope.getByRole("button", { name: "Set" }));

      await waitFor(() => expect(mockUpdateToolSettings).toHaveBeenCalledTimes(1));
      expect(mockUpdateToolSettings.mock.calls[0][0]).not.toHaveProperty(
        "rate_limit_defaults",
      );
    });

    it("prefills a server with no stored limit with the server default, tagged", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      const { input, scope } = limitField("Rate limit for server roots-geospatial-esri-1");

      expect(input).toHaveValue(100000);
      expect(scope.getByText("default")).toBeInTheDocument();
      expect(scope.getByRole("button", { name: "Use default" })).toBeDisabled();
      expect(screen.queryByText(/limit [\d,]+\/min/)).not.toBeInTheDocument();
    });

    it("tags only fields without an explicit value", async () => {
      mockGetToolSettings.mockResolvedValue({
        ...TOOL_SETTINGS,
        server_rate_limits: { "roots-geospatial-esri-1": 60 },
      });
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(await screen.findByText("export_layer"));
      const server = limitField("Rate limit for server roots-geospatial-esri-1");
      const tool = limitField("Rate limit for export_layer");

      expect(server.input).toHaveValue(60);
      expect(server.scope.queryByText("default")).not.toBeInTheDocument();
      expect(server.scope.getByRole("button", { name: "Use default" })).toBeEnabled();
      expect(tool.input).toHaveValue(400);
      expect(tool.scope.getByText("default")).toBeInTheDocument();
      // Only the explicit server limit is badged.
      expect(screen.getAllByText(/limit [\d,]+\/min/)).toHaveLength(1);
      expect(screen.getByText("limit 60/min")).toBeInTheDocument();
    });

    it.each(["0", "1.5", "10000001"])(
      "does not offer Set for the invalid tool limit %p",
      async (value) => {
        const user = userEvent.setup();
        renderExplorer();

        await expandServer(user, "ESRI");
        await user.click(await screen.findByText("export_layer"));
        const { input, scope } = limitField("Rate limit for export_layer");
        await user.clear(input);
        await user.type(input, value);

        expect(scope.getByRole("button", { name: "Set" })).toBeDisabled();
        expect(mockUpdateToolSettings).not.toHaveBeenCalled();
      },
    );

    it("hides every tool of a server with the per-tool override PUT, keeping other fields", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(
        await screen.findByRole("button", { name: "Hide all tools from agents" }),
      );

      // delete_layer is already hidden, so it is not re-sent.
      await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalledTimes(2));
      expect(mockPutToolOverride).toHaveBeenNthCalledWith(
        1,
        "roots-geospatial-esri-1",
        "query_features",
        { hidden: true, description: "Query a feature layer by attribute" },
      );
      expect(mockPutToolOverride).toHaveBeenNthCalledWith(
        2,
        "roots-geospatial-esri-1",
        "export_layer",
        { hidden: true },
      );
      // It is the registry's override, not the platform tool controls.
      expect(mockUpdateToolSettings).not.toHaveBeenCalled();
    });

    it("shows every hidden tool again, clearing hidden on just those", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(
        await screen.findByRole("button", { name: "Show all tools to agents" }),
      );

      await waitFor(() => expect(mockPutToolOverride).toHaveBeenCalledTimes(1));
      expect(mockPutToolOverride).toHaveBeenCalledWith(
        "roots-geospatial-esri-1",
        "delete_layer",
        { hidden: false },
      );
    });

    it("badges a partly hidden server, and offers both bulk actions", async () => {
      const user = userEvent.setup();
      renderExplorer();

      expect(await screen.findByText("1 of 3 hidden")).toBeInTheDocument();
      await expandServer(user, "ESRI");
      expect(
        await screen.findByRole("button", { name: "Hide all tools from agents" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Show all tools to agents" }),
      ).toBeInTheDocument();
    });

    it("badges a fully hidden server 'all hidden' and offers only Show", async () => {
      mockListServerTools.mockResolvedValue({
        ...OPERATOR_TOOLS,
        tools: OPERATOR_TOOLS.tools.map((entry) => ({
          ...entry,
          override: { ...(entry.override ?? {}), hidden: true },
        })),
      });
      const user = userEvent.setup();
      renderExplorer();

      expect(await screen.findByText("all hidden")).toBeInTheDocument();
      await expandServer(user, "ESRI");
      expect(
        await screen.findByRole("button", { name: "Show all tools to agents" }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Hide all tools from agents" }),
      ).not.toBeInTheDocument();
    });

    it("offers only Hide, and no badge, when nothing is hidden", async () => {
      mockListServerTools.mockResolvedValue({
        ...OPERATOR_TOOLS,
        tools: OPERATOR_TOOLS.tools.map((entry) => ({
          ...entry,
          override: null,
        })),
      });
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      expect(
        await screen.findByRole("button", { name: "Hide all tools from agents" }),
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Show all tools to agents" }),
      ).not.toBeInTheDocument();
      expect(screen.queryByText(/hidden$/)).not.toBeInTheDocument();
    });

    it("reports how many tools failed in a bulk change and still applies the rest", async () => {
      mockPutToolOverride
        .mockRejectedValueOnce(new Error("boom"))
        .mockResolvedValueOnce({ definition: { name: "x" } });
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(
        await screen.findByRole("button", { name: "Hide all tools from agents" }),
      );

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "1 of 2 tools could not be updated",
      );
      expect(mockPutToolOverride).toHaveBeenCalledTimes(2);
    });

    it("says nothing about the platform server switch in the explorer", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await screen.findByRole("button", { name: "Hide all tools from agents" });

      expect(screen.queryByText(/Platform tool control/)).not.toBeInTheDocument();
      expect(screen.queryByText(/Separate from/)).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /server for agents/ }),
      ).not.toBeInTheDocument();
      expect(screen.queryByText("disabled for agents")).not.toBeInTheDocument();
    });

    it("sets a server's rate limit, changing only the server map", async () => {
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      const { input, scope } = limitField("Rate limit for server roots-geospatial-esri-1");
      await user.clear(input);
      await user.type(input, "240");
      await user.click(scope.getByRole("button", { name: "Set" }));

      await waitFor(() => expect(mockUpdateToolSettings).toHaveBeenCalledTimes(1));
      const body = mockUpdateToolSettings.mock.calls[0][0];
      expect(body).toEqual({
        expected_revision: 5,
        calls_per_minute: 100000,
        server_rate_limits: { "roots-geospatial-esri-1": 240 },
      });
      expect(body).not.toHaveProperty("tool_rate_limits");
    });

    it("badges an explicitly limited server and resets just its limit", async () => {
      mockGetToolSettings.mockResolvedValue({
        ...TOOL_SETTINGS,
        server_rate_limits: { "roots-geospatial-esri-1": 60, geospatial: 9 },
      });
      const user = userEvent.setup();
      renderExplorer();

      expect(await screen.findByText("limit 60/min")).toBeInTheDocument();
      await expandServer(user, "ESRI");
      const { scope } = limitField("Rate limit for server roots-geospatial-esri-1");
      await user.click(
        await scope.findByRole("button", { name: "Use default" }),
      );

      await waitFor(() =>
        expect(mockUpdateToolSettings).toHaveBeenCalledWith({
          expected_revision: 5,
          calls_per_minute: 100000,
          server_rate_limits: { geospatial: 9 },
        }),
      );
    });

    it("on a 409 re-fetches the settings and asks the admin to try again, without retrying", async () => {
      mockUpdateToolSettings.mockRejectedValue(new ApiError(STALE_REVISION, 409));
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      const { input, scope } = limitField("Rate limit for server roots-geospatial-esri-1");
      await user.clear(input);
      await user.type(input, "30");
      await user.click(scope.getByRole("button", { name: "Set" }));

      expect(
        await screen.findByText("Tool control settings changed — try again."),
      ).toBeInTheDocument();
      await waitFor(() => expect(mockGetToolSettings).toHaveBeenCalledTimes(2));
      expect(mockUpdateToolSettings).toHaveBeenCalledTimes(1);
    });

    it("shows another failure verbatim rather than as a conflict", async () => {
      mockUpdateToolSettings.mockRejectedValue(new ApiError("boom", 500));
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      const { input, scope } = limitField("Rate limit for server roots-geospatial-esri-1");
      await user.clear(input);
      await user.type(input, "30");
      await user.click(scope.getByRole("button", { name: "Set" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("boom");
      expect(
        screen.queryByText("Tool control settings changed — try again."),
      ).not.toBeInTheDocument();
    });
  });

  describe("as a member", () => {
    it("is offered none of the controls and never reads the settings", async () => {
      mockRole = "user";
      const user = userEvent.setup();
      renderExplorer();

      await expandServer(user, "ESRI");
      await user.click(await screen.findByText("query_features"));

      expect(screen.queryByText(/Hide all tools from agents/)).not.toBeInTheDocument();
      expect(screen.queryByText(/Show all tools to agents/)).not.toBeInTheDocument();
      expect(screen.queryByText(/of \d+ hidden|all hidden/)).not.toBeInTheDocument();
      expect(screen.queryByLabelText(/^Rate limit for/)).not.toBeInTheDocument();
      expect(screen.queryByText(/limit \d+\/min/)).not.toBeInTheDocument();
      expect(mockGetToolSettings).not.toHaveBeenCalled();
    });
  });
});

describe("ServerExplorerViewport", () => {
  it("renders the whole registry under the platform title", async () => {
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false, gcTime: 0 },
        mutations: { retry: false },
      },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ServerExplorerViewport {...({} as never)} />
      </QueryClientProvider>,
    );

    expect(await screen.findByText("MCP Registry")).toBeInTheDocument();
  });
});

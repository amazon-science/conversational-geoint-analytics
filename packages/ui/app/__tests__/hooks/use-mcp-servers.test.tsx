/**
 * Contract under test — hooks/use-mcp-servers.ts
 *
 * One data layer for every surface that shows MCP servers. There used to be two
 * cache keys over the same endpoint — ["mcp-servers"] behind the data-sources
 * viewport, which swallowed errors and resolved to [], and a separate
 * ["admin","mcp-servers"] behind the admin screen. Two keys over one endpoint
 * meant the viewport could sit stale behind an admin's back, and the swallowing
 * meant a 403 or a Xylem outage rendered identically to an empty registry. Both
 * are gone: ONE inventory key, errors surfaced.
 *
 * useMcpServers():
 *   - infinite query keyed SERVERS_KEY === ["mcp-servers"] — the single
 *     inventory key, so both surfaces read and invalidate the same cache entry
 *   - each page resolves client.gateway.listServers(100, cursor), the route's
 *     maximum page size; fetchNextPage passes the previous page's next_cursor
 *     and appends the page
 *   - surfaces a load failure rather than resolving to an empty registry
 *
 * useServerTools(serverId):
 *   - keyed [...SERVER_TOOLS_KEY, serverId], resolving listServerTools(serverId)
 *   - does not fire without a server id
 *
 * useServerOperations(serverId, enabled):
 *   - platform-admin-only endpoint, so `enabled` is the caller's gate: with
 *     enabled === false the request is NEVER made. A non-admin surface must not
 *     provoke a 403 for detail it should not have asked for.
 *
 * useUnscopedToolsAudit(enabled):
 *   - keyed TOOLS_AUDIT_KEY; `enabled` is the caller's gate exactly as for
 *     operations — a disabled caller never fires the request.
 *
 * useRefreshServer() / useUnregisterServer():
 *   - call refreshServer / unregisterServer with the server id
 *   - refresh resolves a RefreshOutcome: the server's response plus the names
 *     added/removed relative to the tools cache captured BEFORE the destructive
 *     call — or null diffs when the tools facet was never loaded
 *   - refresh invalidates that one server's tools and operations AND the
 *     inventory AND the audit; it leaves another server's tool cache alone
 *   - unregister invalidates the registry wholesale — the removed server's
 *     tools and operations are no longer reachable, and the audit's rows moved
 *   - a failure propagates and invalidates nothing
 *
 * usePutToolOverride() / useDeleteToolOverride():
 *   - call the client with exactly (serverId, toolName, override) and
 *     (serverId, toolName)
 *   - invalidate the inventory and the audit as well as the server's tools:
 *     curation moves tool_count and hidden_count, so leaving the list alone
 *     would show a count that disagrees with the tools underneath it
 *   - a 403 (the write gate depends on the tool's own scope) propagates
 *
 * The gateway client is the mocked boundary; react-query is real, so
 * invalidation is observed through the cache rather than through a spy — what
 * matters is that the right entries are marked stale, not how.
 */
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

const mockListServers = jest.fn();
const mockListServerTools = jest.fn();
const mockGetServerOperations = jest.fn();
const mockRefreshServer = jest.fn();
const mockUnregisterServer = jest.fn();
const mockPutToolOverride = jest.fn();
const mockDeleteToolOverride = jest.fn();
const mockGetUnscopedToolsAudit = jest.fn();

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
  }),
}));

import {
  SERVERS_KEY,
  SERVER_OPERATIONS_KEY,
  SERVER_TOOLS_KEY,
  TOOLS_AUDIT_KEY,
  useDeleteToolOverride,
  useMcpServers,
  usePutToolOverride,
  useRefreshServer,
  useServerOperations,
  useServerTools,
  useUnregisterServer,
  useUnscopedToolsAudit,
} from "@/hooks/use-mcp-servers";

// --- Fixtures ---------------------------------------------------------------

/** The contract projection: no endpoint, no metadata, no heartbeat fields. */
const serverA = {
  id: "roots-geospatial-esri-1",
  name: "ESRI",
  transport: "streamable-http",
  tool_group: null,
  health_status: "healthy",
  last_seen: "2026-08-20T10:00:00Z",
  tool_count: 12,
};
const serverB = { ...serverA, id: "roots-geospatial-ogc-usgs", name: "USGS OGC" };

const OTHER_SERVER_TOOLS_KEY = [...SERVER_TOOLS_KEY, "roots-geospatial-ogc-usgs"];
const A_TOOLS_KEY = [...SERVER_TOOLS_KEY, "roots-geospatial-esri-1"];
const A_OPERATIONS_KEY = [...SERVER_OPERATIONS_KEY, "roots-geospatial-esri-1"];

function createClientAndWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: Infinity },
      mutations: { retry: false },
    },
  });
  function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  }
  return { queryClient, Wrapper };
}

beforeEach(() => {
  jest.clearAllMocks();
});

// --- Inventory --------------------------------------------------------------

describe("useMcpServers", () => {
  it("requests the registry at the route's maximum page size", async () => {
    mockListServers.mockResolvedValue({
      items: [serverA, serverB],
      next_cursor: null,
      has_more: false,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useMcpServers(), { wrapper: Wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.pages[0].items).toEqual([serverA, serverB]);
    expect(mockListServers).toHaveBeenCalledWith(100, undefined);
    expect(result.current.hasNextPage).toBe(false);
  });

  it("caches the inventory under the one shared key", async () => {
    mockListServers.mockResolvedValue({
      items: [serverA],
      next_cursor: null,
      has_more: false,
    });
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useMcpServers(), { wrapper: Wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(SERVERS_KEY).toEqual(["mcp-servers"]);
    expect(queryClient.getQueryData(SERVERS_KEY)).toEqual({
      pages: [{ items: [serverA], next_cursor: null, has_more: false }],
      pageParams: [undefined],
    });
    // No second, admin-only copy of the same endpoint.
    expect(queryClient.getQueryCache().getAll()).toHaveLength(1);
  });

  it("pages with the previous page's cursor and appends the page", async () => {
    mockListServers
      .mockResolvedValueOnce({
        items: [serverA],
        next_cursor: "c1",
        has_more: true,
      })
      .mockResolvedValueOnce({
        items: [serverB],
        next_cursor: null,
        has_more: false,
      });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useMcpServers(), { wrapper: Wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(true);

    result.current.fetchNextPage();

    await waitFor(() => expect(result.current.data?.pages).toHaveLength(2));
    expect(mockListServers).toHaveBeenLastCalledWith(100, "c1");
    expect(result.current.data?.pages.flatMap((p) => p.items)).toEqual([
      serverA,
      serverB,
    ]);
    expect(result.current.hasNextPage).toBe(false);
  });

  it("stops paging when has_more is set but no cursor came back", async () => {
    // A truthful server never does this, but an absent cursor is the only
    // thing that can actually advance the page, so it wins over the flag.
    mockListServers.mockResolvedValue({
      items: [serverA],
      next_cursor: null,
      has_more: true,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useMcpServers(), { wrapper: Wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(false);
  });

  it("surfaces a load failure rather than resolving to an empty registry", async () => {
    mockListServers.mockRejectedValue(new Error("403 Forbidden"));
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useMcpServers(), { wrapper: Wrapper });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("403 Forbidden");
    expect(result.current.data).toBeUndefined();
  });
});

// --- Per-server tools -------------------------------------------------------

describe("useServerTools", () => {
  const payload = {
    server_id: "roots-geospatial-esri-1",
    tools: [{ definition: { name: "query_features" } }],
    tool_count: 1,
    hidden_count: 2,
  };

  it("reads one server's tools and keys the cache by server id", async () => {
    mockListServerTools.mockResolvedValue(payload);
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useServerTools("roots-geospatial-esri-1"), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockListServerTools).toHaveBeenCalledWith("roots-geospatial-esri-1");
    expect(queryClient.getQueryData(A_TOOLS_KEY)).toEqual(payload);
  });

  it("does not fire without a server id", async () => {
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useServerTools(null), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.fetchStatus).toBe("idle"));
    expect(mockListServerTools).not.toHaveBeenCalled();
  });
});

// --- Operational detail (platform admin only) -------------------------------

describe("useServerOperations", () => {
  it("reads operational detail when the caller says it is allowed to", async () => {
    mockGetServerOperations.mockResolvedValue({
      id: "roots-geospatial-esri-1",
      endpoint: "http://roots-geospatial-esri:8000/mcp",
      transport: "streamable-http",
      heartbeat_enabled: true,
      heartbeat_interval_seconds: 60,
      consecutive_failures: 0,
      total_tool_count: 14,
    });
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(
      () => useServerOperations("roots-geospatial-esri-1", true),
      { wrapper: Wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGetServerOperations).toHaveBeenCalledWith("roots-geospatial-esri-1");
    expect(queryClient.getQueryData(A_OPERATIONS_KEY)).toBeDefined();
  });

  it("never asks when disabled, so a non-admin cannot provoke the 403", async () => {
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(
      () => useServerOperations("roots-geospatial-esri-1", false),
      { wrapper: Wrapper },
    );

    await waitFor(() => expect(result.current.fetchStatus).toBe("idle"));
    expect(mockGetServerOperations).not.toHaveBeenCalled();
    expect(result.current.isError).toBe(false);
  });

  it("does not fire without a server id even when enabled", async () => {
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useServerOperations(null, true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.fetchStatus).toBe("idle"));
    expect(mockGetServerOperations).not.toHaveBeenCalled();
  });
});

// --- Unscoped-tools audit (platform-admin gated) ------------------------------

describe("useUnscopedToolsAudit", () => {
  const audit = {
    total_tools: 40,
    unscoped_count: 3,
    by_server: { "roots-geospatial-esri-1": ["a", "b"] },
  };

  it("fetches and caches the audit under TOOLS_AUDIT_KEY when enabled", async () => {
    mockGetUnscopedToolsAudit.mockResolvedValue(audit);
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useUnscopedToolsAudit(true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGetUnscopedToolsAudit).toHaveBeenCalledTimes(1);
    expect(queryClient.getQueryData(TOOLS_AUDIT_KEY)).toEqual(audit);
  });

  it("never fires when disabled", async () => {
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useUnscopedToolsAudit(false), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.fetchStatus).toBe("idle"));
    expect(mockGetUnscopedToolsAudit).not.toHaveBeenCalled();
    expect(result.current.isError).toBe(false);
  });
});

// --- Invalidation helpers ---------------------------------------------------

/**
 * Observes invalidation through the query cache rather than a spy: what matters
 * is which entries are marked stale, not how they got there.
 */
function renderMutation<T>(useMutationHook: () => T) {
  const { queryClient, Wrapper } = createClientAndWrapper();
  const rendered = renderHook(useMutationHook, { wrapper: Wrapper });
  return { ...rendered, queryClient };
}

function invalidatedKeys(queryClient: QueryClient): string[][] {
  return queryClient
    .getQueryCache()
    .getAll()
    .filter((query) => query.state.isInvalidated)
    .map((query) => query.queryKey as string[]);
}

/**
 * Seeds every cache a write could touch, including a *second* server's tools —
 * so a per-server invalidation can be shown not to reach across.
 */
function seedCaches(queryClient: QueryClient) {
  // The inventory is an infinite query, so its cache entry is page-shaped.
  queryClient.setQueryData(SERVERS_KEY, {
    pages: [{ items: [serverA, serverB], next_cursor: null, has_more: false }],
    pageParams: [undefined],
  });
  queryClient.setQueryData(A_TOOLS_KEY, { server_id: serverA.id, tools: [] });
  queryClient.setQueryData(A_OPERATIONS_KEY, { id: serverA.id });
  queryClient.setQueryData(OTHER_SERVER_TOOLS_KEY, {
    server_id: serverB.id,
    tools: [],
  });
  queryClient.setQueryData(TOOLS_AUDIT_KEY, {
    total_tools: 0,
    unscoped_count: 0,
    by_server: {},
  });
}

// --- Registry writes --------------------------------------------------------

describe("useRefreshServer", () => {
  it("refreshes one server and invalidates its tools, its operations, the inventory, and the audit", async () => {
    mockRefreshServer.mockResolvedValue({
      server_id: "roots-geospatial-esri-1",
      tools: [],
      tool_count: 7,
    });
    const { result, queryClient } = renderMutation(() => useRefreshServer());
    seedCaches(queryClient);

    result.current.mutate("roots-geospatial-esri-1");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockRefreshServer).toHaveBeenCalledWith("roots-geospatial-esri-1");
    expect(invalidatedKeys(queryClient)).toEqual(
      expect.arrayContaining([
        SERVERS_KEY,
        A_TOOLS_KEY,
        A_OPERATIONS_KEY,
        TOOLS_AUDIT_KEY,
      ]),
    );
    // A refresh of one server says nothing about another server's tools.
    expect(invalidatedKeys(queryClient)).not.toEqual(
      expect.arrayContaining([OTHER_SERVER_TOOLS_KEY]),
    );
  });

  it("diffs the response against the tools cache captured before the call", async () => {
    mockRefreshServer.mockResolvedValue({
      server_id: "roots-geospatial-esri-1",
      tools: [{ name: "b" }, { name: "c" }],
      tool_count: 2,
    });
    const { result, queryClient } = renderMutation(() => useRefreshServer());
    queryClient.setQueryData(A_TOOLS_KEY, {
      server_id: serverA.id,
      tools: [{ definition: { name: "a" } }, { definition: { name: "b" } }],
    });

    result.current.mutate("roots-geospatial-esri-1");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual({
      result: {
        server_id: "roots-geospatial-esri-1",
        tools: [{ name: "b" }, { name: "c" }],
        tool_count: 2,
      },
      added: ["c"],
      removed: ["a"],
    });
  });

  it("treats a response with no tools list as having removed everything", async () => {
    mockRefreshServer.mockResolvedValue({
      server_id: "roots-geospatial-esri-1",
      tool_count: 0,
    });
    const { result, queryClient } = renderMutation(() => useRefreshServer());
    queryClient.setQueryData(A_TOOLS_KEY, {
      server_id: serverA.id,
      tools: [{ definition: { name: "a" } }],
    });

    result.current.mutate("roots-geospatial-esri-1");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.added).toEqual([]);
    expect(result.current.data?.removed).toEqual(["a"]);
  });

  it("reports null diffs when the tools facet was never loaded", async () => {
    mockRefreshServer.mockResolvedValue({
      server_id: "roots-geospatial-esri-1",
      tools: [{ name: "a" }],
      tool_count: 1,
    });
    const { result } = renderMutation(() => useRefreshServer());

    result.current.mutate("roots-geospatial-esri-1");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.added).toBeNull();
    expect(result.current.data?.removed).toBeNull();
    expect(result.current.data?.result.tool_count).toBe(1);
  });

  it("propagates a refresh failure without invalidating anything", async () => {
    mockRefreshServer.mockRejectedValue(new Error("503 Server unreachable"));
    const { result, queryClient } = renderMutation(() => useRefreshServer());
    seedCaches(queryClient);

    result.current.mutate("roots-geospatial-esri-1");

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe(
      "503 Server unreachable",
    );
    expect(invalidatedKeys(queryClient)).toEqual([]);
  });
});

describe("useUnregisterServer", () => {
  it("unregisters a server and invalidates the registry wholesale", async () => {
    mockUnregisterServer.mockResolvedValue({
      status: "unregistered",
      server_id: "roots-geospatial-ogc-usgs",
    });
    const { result, queryClient } = renderMutation(() => useUnregisterServer());
    seedCaches(queryClient);

    result.current.mutate("roots-geospatial-ogc-usgs");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockUnregisterServer).toHaveBeenCalledWith("roots-geospatial-ogc-usgs");
    // The removed server's tools are no longer reachable, so every per-server
    // cache goes with the inventory.
    expect(invalidatedKeys(queryClient)).toEqual(
      expect.arrayContaining([
        SERVERS_KEY,
        A_TOOLS_KEY,
        A_OPERATIONS_KEY,
        OTHER_SERVER_TOOLS_KEY,
        TOOLS_AUDIT_KEY,
      ]),
    );
  });

  it("propagates the 403 a non-admin gets and leaves the cached list intact", async () => {
    mockUnregisterServer.mockRejectedValue(
      new Error("Platform administrator role required"),
    );
    const { result, queryClient } = renderMutation(() => useUnregisterServer());
    seedCaches(queryClient);

    result.current.mutate("roots-geospatial-ogc-usgs");

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toMatch(
      /platform administrator/i,
    );
    expect(queryClient.getQueryData(SERVERS_KEY)).toEqual({
      pages: [
        { items: [serverA, serverB], next_cursor: null, has_more: false },
      ],
      pageParams: [undefined],
    });
    expect(invalidatedKeys(queryClient)).toEqual([]);
  });
});

// --- Curation writes --------------------------------------------------------

describe("usePutToolOverride", () => {
  it("writes the override for one tool and invalidates the inventory too", async () => {
    mockPutToolOverride.mockResolvedValue({
      definition: { name: "query_features" },
      override: { hidden: true },
    });
    const { result, queryClient } = renderMutation(() => usePutToolOverride());
    seedCaches(queryClient);

    result.current.mutate({
      serverId: "roots-geospatial-esri-1",
      toolName: "query_features",
      override: { hidden: true },
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockPutToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "query_features",
      { hidden: true },
    );
    // The inventory carries tool_count, which curation just moved.
    expect(invalidatedKeys(queryClient)).toEqual(
      expect.arrayContaining([
        SERVERS_KEY,
        A_TOOLS_KEY,
        A_OPERATIONS_KEY,
        TOOLS_AUDIT_KEY,
      ]),
    );
    expect(invalidatedKeys(queryClient)).not.toEqual(
      expect.arrayContaining([OTHER_SERVER_TOOLS_KEY]),
    );
  });

  it("passes a reworded definition through untouched", async () => {
    mockPutToolOverride.mockResolvedValue({
      definition: { name: "query_features" },
    });
    const { result } = renderMutation(() => usePutToolOverride());
    const override = {
      description: "Query a feature layer by attribute",
      input_schema: { type: "object", properties: {} },
    };

    result.current.mutate({
      serverId: "roots-geospatial-esri-1",
      toolName: "query_features",
      override,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockPutToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "query_features",
      override,
    );
  });

  it("propagates a curation 403 without invalidating anything", async () => {
    mockPutToolOverride.mockRejectedValue(
      new Error("write scope required in workspace ws-1"),
    );
    const { result, queryClient } = renderMutation(() => usePutToolOverride());
    seedCaches(queryClient);

    result.current.mutate({
      serverId: "roots-geospatial-esri-1",
      toolName: "query_features",
      override: { hidden: true },
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toMatch(/write scope/i);
    expect(invalidatedKeys(queryClient)).toEqual([]);
  });
});

describe("useDeleteToolOverride", () => {
  it("reverts one tool and invalidates the inventory too", async () => {
    mockDeleteToolOverride.mockResolvedValue({
      definition: { name: "query_features" },
      override: null,
    });
    const { result, queryClient } = renderMutation(() =>
      useDeleteToolOverride(),
    );
    seedCaches(queryClient);

    result.current.mutate({
      serverId: "roots-geospatial-esri-1",
      toolName: "query_features",
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockDeleteToolOverride).toHaveBeenCalledWith(
      "roots-geospatial-esri-1",
      "query_features",
    );
    expect(invalidatedKeys(queryClient)).toEqual(
      expect.arrayContaining([
        SERVERS_KEY,
        A_TOOLS_KEY,
        A_OPERATIONS_KEY,
        TOOLS_AUDIT_KEY,
      ]),
    );
    expect(invalidatedKeys(queryClient)).not.toEqual(
      expect.arrayContaining([OTHER_SERVER_TOOLS_KEY]),
    );
  });

  it("propagates a revert failure without invalidating anything", async () => {
    mockDeleteToolOverride.mockRejectedValue(new Error("404 Tool not found"));
    const { result, queryClient } = renderMutation(() =>
      useDeleteToolOverride(),
    );
    seedCaches(queryClient);

    result.current.mutate({
      serverId: "roots-geospatial-esri-1",
      toolName: "gone",
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("404 Tool not found");
    expect(invalidatedKeys(queryClient)).toEqual([]);
  });
});

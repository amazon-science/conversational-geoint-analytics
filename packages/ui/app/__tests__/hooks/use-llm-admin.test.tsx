/**
 * Contract under test — hooks/use-llm-admin.ts
 *
 * The data layer behind the LLM Control viewport. Every route is
 * platform-admin gated server-side, so every read hook takes an `enabled`
 * flag: with enabled === false the request is NEVER made — a non-admin surface
 * must not provoke the 403.
 *
 * useLlmSettings(enabled):
 *   - keyed LLM_SETTINGS_KEY, resolves getLlmSettings(); a failure surfaces as
 *     an error, never as a silent empty policy.
 *
 * useUpdateLlmSettings():
 *   - success seeds the settings cache with the returned policy and
 *     invalidates history (a new entry exists) and the model catalog
 *     (governance moves selectable/policy_action); unrelated keys untouched.
 *   - a 409 (revision conflict) invalidates the settings cache ONLY — the
 *     re-fetch is how the caller learns what changed — and the request is
 *     never re-fired. Blind retry is exactly the clobber the revision guards.
 *   - any other failure invalidates nothing.
 *
 * useLlmModels(selectable, enabled): keyed per selectable flag, so the routing
 * pick list (true) and the discovery table (false) coexist.
 *
 * useLlmSettingsHistory(cursor, enabled): passes (cursor, 50) through.
 *
 * useModelDiscoveryStatus(enabled, pollBaseline) + hasDiscoveryAdvanced:
 *   - pollBaseline === undefined → one fetch, no polling.
 *   - while armed, refetches on DISCOVERY_POLL_MS until refreshed_at advances
 *     past the baseline. `running` NEVER stops or drives the poll: the flag is
 *     per-replica, so a refresh completing elsewhere advances refreshed_at
 *     while this replica reports running:false throughout.
 *
 * useTriggerModelDiscovery(): passes the region scope through and seeds the
 * status cache from the 202 body.
 *
 * useDiscoveryPolling(enabled): the armed poll's safety valve — a refresh that
 * never advances refreshed_at (it failed, and a failed refresh persists no
 * snapshot) exits after DISCOVERY_POLL_TIMEOUT_MS, reporting pollTimedOut and
 * asking nothing further of the server. Re-arming clears the verdict.
 *
 * The entmoot client is the mocked boundary; react-query is real, so
 * invalidation is observed through the cache rather than through a spy.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import { ApiError } from "@fangorn/core";

const mockGetLlmSettings = jest.fn();
const mockUpdateLlmSettings = jest.fn();
const mockListLlmSettingsHistory = jest.fn();
const mockListLlmModels = jest.fn();
const mockTriggerModelDiscovery = jest.fn();
const mockGetModelDiscoveryStatus = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    entmoot: {
      getLlmSettings: (...args: unknown[]) => mockGetLlmSettings(...args),
      updateLlmSettings: (...args: unknown[]) =>
        mockUpdateLlmSettings(...args),
      listLlmSettingsHistory: (...args: unknown[]) =>
        mockListLlmSettingsHistory(...args),
      listLlmModels: (...args: unknown[]) => mockListLlmModels(...args),
      triggerModelDiscovery: (...args: unknown[]) =>
        mockTriggerModelDiscovery(...args),
      getModelDiscoveryStatus: (...args: unknown[]) =>
        mockGetModelDiscoveryStatus(...args),
    },
  }),
}));

import {
  DISCOVERY_POLL_MS,
  DISCOVERY_POLL_TIMEOUT_MS,
  LLM_DISCOVERY_KEY,
  LLM_HISTORY_KEY,
  LLM_MODELS_KEY,
  LLM_SETTINGS_KEY,
  hasDiscoveryAdvanced,
  useDiscoveryPolling,
  useLlmModels,
  useLlmSettings,
  useLlmSettingsHistory,
  useModelDiscoveryStatus,
  useTriggerModelDiscovery,
  useUpdateLlmSettings,
} from "@/hooks/use-llm-admin";

// --- Fixtures ---------------------------------------------------------------

const PRIMARY = {
  provider: "bedrock_runtime",
  model_id: "anthropic.claude-sonnet",
  region: "us-east-1",
  project_id: null,
  routing_scope: "regional",
  geography: null,
} as const;

const SETTINGS = {
  primary: PRIMARY,
  fallbacks: [],
  model_policy: { default_action: "deny", rules: [] },
  revision: 3,
  updated_at: "2026-09-01T10:00:00Z",
  updated_by: "duncan",
};

const UNRELATED_KEY = ["mcp-servers"];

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

function invalidatedKeys(queryClient: QueryClient): unknown[][] {
  return queryClient
    .getQueryCache()
    .getAll()
    .filter((query) => query.state.isInvalidated)
    .map((query) => query.queryKey as unknown[]);
}

/** Seeds every cache a settings write could touch, plus an unrelated key. */
function seedCaches(queryClient: QueryClient) {
  queryClient.setQueryData(LLM_SETTINGS_KEY, SETTINGS);
  queryClient.setQueryData([...LLM_HISTORY_KEY, null], {
    items: [],
    next_cursor: null,
    has_more: false,
  });
  queryClient.setQueryData([...LLM_MODELS_KEY, true], []);
  queryClient.setQueryData(UNRELATED_KEY, { items: [] });
}

beforeEach(() => {
  jest.clearAllMocks();
});

// --- Settings read ------------------------------------------------------------

describe("useLlmSettings", () => {
  it("fetches the policy and caches it under LLM_SETTINGS_KEY", async () => {
    mockGetLlmSettings.mockResolvedValue(SETTINGS);
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useLlmSettings(true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(queryClient.getQueryData(LLM_SETTINGS_KEY)).toEqual(SETTINGS);
  });

  it("surfaces a load failure rather than a silent empty policy", async () => {
    mockGetLlmSettings.mockRejectedValue(new Error("500 store unreachable"));
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useLlmSettings(true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe(
      "500 store unreachable",
    );
    expect(result.current.data).toBeUndefined();
  });

  it("never asks when disabled, so a non-admin cannot provoke the 403", async () => {
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useLlmSettings(false), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.fetchStatus).toBe("idle"));
    expect(mockGetLlmSettings).not.toHaveBeenCalled();
    expect(result.current.isError).toBe(false);
  });
});

// --- Settings write -----------------------------------------------------------

describe("useUpdateLlmSettings", () => {
  it("seeds the settings cache and invalidates history and models on success", async () => {
    const updated = { ...SETTINGS, revision: 4 };
    mockUpdateLlmSettings.mockResolvedValue(updated);
    const { queryClient, Wrapper } = createClientAndWrapper();
    seedCaches(queryClient);

    const { result } = renderHook(() => useUpdateLlmSettings(), {
      wrapper: Wrapper,
    });
    result.current.mutate({
      expected_revision: 3,
      primary: PRIMARY,
      fallbacks: [],
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(queryClient.getQueryData(LLM_SETTINGS_KEY)).toEqual(updated);
    expect(invalidatedKeys(queryClient)).toEqual(
      expect.arrayContaining([
        [...LLM_HISTORY_KEY, null],
        [...LLM_MODELS_KEY, true],
      ]),
    );
    // A policy write says nothing about unrelated caches.
    expect(invalidatedKeys(queryClient)).not.toEqual(
      expect.arrayContaining([UNRELATED_KEY]),
    );
  });

  it("on a 409 invalidates the settings cache only and never re-fires", async () => {
    mockUpdateLlmSettings.mockRejectedValue(
      new ApiError("revision 3 expected, found 4", 409),
    );
    const { queryClient, Wrapper } = createClientAndWrapper();
    seedCaches(queryClient);

    const { result } = renderHook(() => useUpdateLlmSettings(), {
      wrapper: Wrapper,
    });
    result.current.mutate({
      expected_revision: 3,
      primary: PRIMARY,
      fallbacks: [],
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    // No blind retry: the caller re-reads and re-decides, never the hook.
    expect(mockUpdateLlmSettings).toHaveBeenCalledTimes(1);
    const invalidated = invalidatedKeys(queryClient);
    expect(invalidated).toEqual([LLM_SETTINGS_KEY]);
  });

  it("invalidates nothing on a non-409 failure", async () => {
    mockUpdateLlmSettings.mockRejectedValue(new Error("500 store gone"));
    const { queryClient, Wrapper } = createClientAndWrapper();
    seedCaches(queryClient);

    const { result } = renderHook(() => useUpdateLlmSettings(), {
      wrapper: Wrapper,
    });
    result.current.mutate({
      expected_revision: 3,
      primary: PRIMARY,
      fallbacks: [],
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(invalidatedKeys(queryClient)).toEqual([]);
  });
});

// --- Catalog reads ------------------------------------------------------------

describe("useLlmModels", () => {
  it("passes the selectable flag through and keys the cache per flag", async () => {
    mockListLlmModels.mockResolvedValue([]);
    const { queryClient, Wrapper } = createClientAndWrapper();
    queryClient.setQueryData([...LLM_MODELS_KEY, true], [{ marker: true }]);

    const { result } = renderHook(() => useLlmModels(false, true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockListLlmModels).toHaveBeenCalledWith(false);
    // Both flags coexist: the full snapshot did not overwrite the pick list.
    expect(queryClient.getQueryData([...LLM_MODELS_KEY, false])).toEqual([]);
    expect(queryClient.getQueryData([...LLM_MODELS_KEY, true])).toEqual([
      { marker: true },
    ]);
  });
});

describe("useLlmSettingsHistory", () => {
  it("passes the cursor and page size through", async () => {
    mockListLlmSettingsHistory.mockResolvedValue({
      items: [],
      next_cursor: null,
      has_more: false,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useLlmSettingsHistory("abc", true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockListLlmSettingsHistory).toHaveBeenCalledWith("abc", 50);
  });
});

// --- Discovery ----------------------------------------------------------------

describe("useTriggerModelDiscovery", () => {
  it("passes the region scope through and seeds the status cache from the 202 body", async () => {
    const body = {
      running: true,
      refreshed_at: null,
      model_count: null,
      stale: null,
      errors: {},
    };
    mockTriggerModelDiscovery.mockResolvedValue(body);
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useTriggerModelDiscovery(), {
      wrapper: Wrapper,
    });
    result.current.mutate("all-regions");

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockTriggerModelDiscovery).toHaveBeenCalledWith("all-regions");
    expect(queryClient.getQueryData(LLM_DISCOVERY_KEY)).toEqual(body);
  });
});

describe("hasDiscoveryAdvanced", () => {
  const T1 = "2026-09-01T10:00:00Z";
  const T2 = "2026-09-01T10:05:00Z";

  it.each([
    [undefined, null, false],
    [{ running: false, refreshed_at: null }, null, false],
    [{ running: false, refreshed_at: T1 }, null, true],
    [{ running: false, refreshed_at: T1 }, T1, false],
    [{ running: false, refreshed_at: T2 }, T1, true],
  ] as const)("(%p, %p) → %p", (status, baseline, expected) => {
    expect(
      hasDiscoveryAdvanced(
        status as Parameters<typeof hasDiscoveryAdvanced>[0],
        baseline,
      ),
    ).toBe(expected);
  });
});

describe("useModelDiscoveryStatus", () => {
  const T0 = "2026-09-01T10:00:00Z";
  const T1 = "2026-09-01T10:05:00Z";

  beforeEach(() => {
    jest.useFakeTimers();
  });
  afterEach(() => {
    jest.useRealTimers();
  });

  it("fetches exactly once when no baseline is armed", async () => {
    mockGetModelDiscoveryStatus.mockResolvedValue({
      running: false,
      refreshed_at: T0,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(
      () => useModelDiscoveryStatus(true, undefined),
      { wrapper: Wrapper },
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    await act(async () => {
      await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_MS * 3);
    });
    expect(mockGetModelDiscoveryStatus).toHaveBeenCalledTimes(1);
  });

  it("keeps polling while refreshed_at has not advanced — running:false does not stop it", async () => {
    // The per-replica trap: a refresh in flight on another pod reports
    // running:false here the whole time. Only refreshed_at advancing counts.
    mockGetModelDiscoveryStatus.mockResolvedValue({
      running: false,
      refreshed_at: T0,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useModelDiscoveryStatus(true, T0), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const callsAfterFirst = mockGetModelDiscoveryStatus.mock.calls.length;

    await act(async () => {
      await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_MS + 50);
    });
    await waitFor(() =>
      expect(mockGetModelDiscoveryStatus.mock.calls.length).toBeGreaterThan(
        callsAfterFirst,
      ),
    );
  });

  it("stops polling once refreshed_at advances past the baseline", async () => {
    mockGetModelDiscoveryStatus
      .mockResolvedValueOnce({ running: false, refreshed_at: T0 })
      .mockResolvedValue({ running: false, refreshed_at: T1 });
    const { queryClient, Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useModelDiscoveryStatus(true, T0), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    // Poll ticks bring the advanced snapshot (bounded advancement — the
    // notification flush can lag one tick under fake timers).
    const snapshot = () =>
      queryClient.getQueryData<{ refreshed_at: string | null }>(
        LLM_DISCOVERY_KEY,
      );
    for (let tick = 0; tick < 5 && snapshot()?.refreshed_at !== T1; tick++) {
      await act(async () => {
        await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_MS + 50);
      });
    }
    expect(snapshot()?.refreshed_at).toBe(T1);
    const callsAtAdvance = mockGetModelDiscoveryStatus.mock.calls.length;

    // Advanced past the baseline → the interval callback returns false and
    // no further request fires.
    await act(async () => {
      await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_MS * 3);
    });
    expect(mockGetModelDiscoveryStatus).toHaveBeenCalledTimes(callsAtAdvance);
  });
});

// --- Discovery polling safety valve -------------------------------------------

describe("useDiscoveryPolling", () => {
  const T0 = "2026-09-01T10:00:00Z";

  beforeEach(() => {
    jest.useFakeTimers();
  });
  afterEach(() => {
    jest.useRealTimers();
  });

  it("gives up after DISCOVERY_POLL_TIMEOUT_MS when refreshed_at never advances", async () => {
    // A wholly failed refresh persists no snapshot, so refreshed_at stays put
    // forever. The timeout is the only exit — without it the hook polls for the
    // life of the page and the operator is never told to try again.
    mockGetModelDiscoveryStatus.mockResolvedValue({
      running: false,
      refreshed_at: T0,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useDiscoveryPolling(true), {
      wrapper: Wrapper,
    });

    await waitFor(() => expect(result.current.statusQuery.isSuccess).toBe(true));

    act(() => {
      result.current.armPolling(T0);
    });
    expect(result.current.polling).toBe(true);
    expect(result.current.pollTimedOut).toBe(false);

    await act(async () => {
      await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_TIMEOUT_MS + 1);
    });

    expect(result.current.polling).toBe(false);
    expect(result.current.pollTimedOut).toBe(true);

    // Disarmed: the interval is gone, so nothing else is asked of the server.
    const callsAtTimeout = mockGetModelDiscoveryStatus.mock.calls.length;
    await act(async () => {
      await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_MS * 3);
    });
    expect(mockGetModelDiscoveryStatus).toHaveBeenCalledTimes(callsAtTimeout);
  });

  it("clears a previous timeout verdict when polling is re-armed", async () => {
    mockGetModelDiscoveryStatus.mockResolvedValue({
      running: false,
      refreshed_at: T0,
    });
    const { Wrapper } = createClientAndWrapper();

    const { result } = renderHook(() => useDiscoveryPolling(true), {
      wrapper: Wrapper,
    });
    await waitFor(() => expect(result.current.statusQuery.isSuccess).toBe(true));

    act(() => {
      result.current.armPolling(T0);
    });
    await act(async () => {
      await jest.advanceTimersByTimeAsync(DISCOVERY_POLL_TIMEOUT_MS + 1);
    });
    expect(result.current.pollTimedOut).toBe(true);

    act(() => {
      result.current.armPolling(T0);
    });
    expect(result.current.pollTimedOut).toBe(false);
    expect(result.current.polling).toBe(true);
  });
});

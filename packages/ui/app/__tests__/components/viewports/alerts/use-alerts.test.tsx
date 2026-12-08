/**
 * Tests for components/viewports/alerts/use-alerts.ts
 *
 * The alerts surface is a declared-state REST model: a script declares a
 * alert's state, so the UI never computes it. The hooks are thin wrappers
 * over the xylem client (the same access pattern as the scripts viewport) —
 * NOT MCP tool calls.
 *
 * alertKeys — react-query key factory:
 *   all=["alerts"], lists()=["alerts","list"],
 *   list(ws)=["alerts","list",ws], feed(ws)=["alerts","feed",ws],
 *   detail(id)=["alerts","detail",id].
 *
 * useAlertList() — the alert wall (every alert in the workspace):
 *   1. Fetches via client.xylem.listAlerts() (a bare AlertSummary[]);
 *      normalizes a non-array payload to [].
 *   2. Is disabled (never fetches) when the client has no workspace.
 *   3. Re-fetches on the "fangorn:refresh-datasets" window event.
 *
 * useAlertFeed() — the caller's notification feed:
 *   4. Fetches via client.xylem.getAlertFeed(); disabled without a workspace.
 *
 * useAlertDetail(id) — one alert with its evidence:
 *   5. Fetches via client.xylem.getAlert(id); disabled when id is null.
 *
 * useAcknowledgeAlert() — per-user dismiss from the feed:
 *   6. Calls client.xylem.acknowledgeAlert(id).
 *   7. Optimistically drops the alert from the cached feed on mutate.
 *   8. Rolls the feed back on error, and invalidates the feed on settle.
 *
 * useDeleteAlert() — outright delete:
 *   9. Calls client.xylem.deleteAlert(id) and invalidates all alert queries.
 */

import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  alertKeys,
  useAlertList,
  useAlertFeed,
  useAlertDetail,
  useAcknowledgeAlert,
  useDeleteAlert,
} from "@/components/viewports/alerts/use-alerts";

// ---------------------------------------------------------------------------
// SDK client boundary mock (network)
// ---------------------------------------------------------------------------

const mockListAlerts = jest.fn();
const mockGetAlertFeed = jest.fn();
const mockGetAlert = jest.fn();
const mockAcknowledgeAlert = jest.fn();
const mockDeleteAlert = jest.fn();

const mockClient = {
  workspace: "ws-1" as string | null,
  entmoot: {
    listAlerts: (...args: unknown[]) => mockListAlerts(...args),
    getAlertFeed: (...args: unknown[]) => mockGetAlertFeed(...args),
    getAlert: (...args: unknown[]) => mockGetAlert(...args),
    acknowledgeAlert: (...args: unknown[]) => mockAcknowledgeAlert(...args),
    deleteAlert: (...args: unknown[]) => mockDeleteAlert(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

function createWrapper() {
  // gcTime: Infinity so cache entries seeded via setQueryData (which have no
  // observers) survive long enough for the tests to inspect them.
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

// AlertSummary-shaped fixture (GET /alerts, GET /alerts/feed): omits details.
function summary(overrides: Record<string, unknown> & { id: string }) {
  return {
    workspace_id: "ws-1",
    name: "Untitled alert",
    description: "",
    script_id: "script-1",
    state: "ok",
    reason: "",
    state_changed_at: null,
    last_run_at: null,
    ...overrides,
  };
}

// Full Alert-shaped fixture (GET /alerts/{id}): includes evidence + lineage.
function alert(overrides: Record<string, unknown> & { id: string }) {
  return {
    workspace_id: "ws-1",
    name: "Untitled alert",
    description: "",
    script_id: "script-1",
    state: "ok",
    reason: "",
    details: {},
    source_dataset_ids: [],
    state_changed_at: null,
    last_execution_id: null,
    last_run_at: null,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockClient.workspace = "ws-1";
  mockListAlerts.mockResolvedValue([]);
  mockGetAlertFeed.mockResolvedValue([]);
  mockAcknowledgeAlert.mockResolvedValue(undefined);
  mockDeleteAlert.mockResolvedValue(undefined);
});

// ---------------------------------------------------------------------------
// alertKeys
// ---------------------------------------------------------------------------

describe("alertKeys", () => {
  it("builds hierarchical query keys", () => {
    expect(alertKeys.all).toEqual(["alerts"]);
    expect(alertKeys.lists()).toEqual(["alerts", "list"]);
    expect(alertKeys.list("ws-1")).toEqual(["alerts", "list", "ws-1"]);
    expect(alertKeys.feed("ws-1")).toEqual(["alerts", "feed", "ws-1"]);
    expect(alertKeys.detail("a-1")).toEqual(["alerts", "detail", "a-1"]);
  });

  it("does not share cached list keys across workspaces", () => {
    expect(alertKeys.list("ws-1")).not.toEqual(alertKeys.list("ws-2"));
    expect(alertKeys.feed("ws-1")).not.toEqual(alertKeys.feed("ws-2"));
  });
});

// ---------------------------------------------------------------------------
// useAlertList — the alert wall
// ---------------------------------------------------------------------------

describe("useAlertList", () => {
  it("fetches listAlerts and returns the alerts, scoped by workspace", async () => {
    const rows = [
      summary({ id: "a-1", name: "Dark ships", state: "alarm" }),
      summary({ id: "a-2", name: "Loitering" }),
    ];
    mockListAlerts.mockResolvedValue(rows);

    const { queryClient, Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockListAlerts).toHaveBeenCalled();
    expect(result.current.data!.map((a) => a.id)).toEqual(["a-1", "a-2"]);
    // The cache key must be scoped by workspace so switching workspaces
    // cannot reuse another workspace's alerts.
    expect(queryClient.getQueryData(alertKeys.list("ws-1"))).toEqual(rows);
  });

  it("normalizes a non-array payload to []", async () => {
    // `Array.isArray(rows) ? rows : []` at the boundary keeps every consumer
    // safe from `.filter is not a function` mid-render.
    mockListAlerts.mockResolvedValue({ items: [] } as unknown as never);
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([]);
  });

  it("does not fetch when there is no workspace", async () => {
    mockClient.workspace = null;
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockListAlerts).not.toHaveBeenCalled();
  });

  it("refetches when the fangorn:refresh-datasets event fires", async () => {
    mockListAlerts.mockResolvedValue([summary({ id: "a-1" })]);
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.data).toHaveLength(1));

    mockListAlerts.mockResolvedValue([
      summary({ id: "a-1" }),
      summary({ id: "a-new" }),
    ]);
    act(() => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });
    await waitFor(() => expect(result.current.data).toHaveLength(2));
    expect(result.current.data!.map((a) => a.id)).toContain("a-new");
  });

  it("surfaces fetch failures as query errors", async () => {
    mockListAlerts.mockRejectedValue(new Error("xylem down"));
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("xylem down");
  });

  it("follows a state change on the next poll", async () => {
    // The wall is where a reader looks to see what is wrong *now*, so a state
    // transition declared by a run must land without a remount or a reload.
    jest.useFakeTimers();
    try {
      mockListAlerts.mockResolvedValue([
        summary({ id: "a-1", name: "anchorage", state: "alarm" }),
      ]);
      const { Wrapper } = createWrapper();
      const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
      await waitFor(() => expect(result.current.data?.[0].state).toBe("alarm"));

      mockListAlerts.mockResolvedValue([
        summary({ id: "a-1", name: "anchorage", state: "ok" }),
      ]);
      await act(async () => {
        jest.advanceTimersByTime(1000 * 16);
      });

      await waitFor(() => expect(result.current.data?.[0].state).toBe("ok"));
    } finally {
      jest.useRealTimers();
    }
  });

  it("drops an alert the server no longer returns", async () => {
    // A script deletion cascades its alerts away server-side; the wall must not
    // keep rendering the card (the deleted-but-still-shown card I hit live).
    jest.useFakeTimers();
    try {
      mockListAlerts.mockResolvedValue([summary({ id: "a-1", state: "alarm" })]);
      const { Wrapper } = createWrapper();
      const { result } = renderHook(() => useAlertList(), { wrapper: Wrapper });
      await waitFor(() => expect(result.current.data).toHaveLength(1));

      mockListAlerts.mockResolvedValue([]);
      await act(async () => {
        jest.advanceTimersByTime(1000 * 16);
      });

      await waitFor(() => expect(result.current.data).toHaveLength(0));
    } finally {
      jest.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// useAlertFeed — the caller's notification feed
// ---------------------------------------------------------------------------

describe("useAlertFeed", () => {
  it("fetches getAlertFeed and returns the feed, scoped by workspace", async () => {
    const rows = [summary({ id: "a-1", state: "alarm" })];
    mockGetAlertFeed.mockResolvedValue(rows);

    const { queryClient, Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertFeed(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockGetAlertFeed).toHaveBeenCalled();
    expect(result.current.data).toEqual(rows);
    expect(queryClient.getQueryData(alertKeys.feed("ws-1"))).toEqual(rows);
  });

  it("normalizes a non-array payload to []", async () => {
    mockGetAlertFeed.mockResolvedValue(null as unknown as never);
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertFeed(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([]);
  });

  it("does not fetch when there is no workspace", async () => {
    mockClient.workspace = null;
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertFeed(), { wrapper: Wrapper });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetAlertFeed).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// useAlertDetail — one alert with its evidence
// ---------------------------------------------------------------------------

describe("useAlertDetail", () => {
  it("is disabled when the id is null", async () => {
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertDetail(null), {
      wrapper: Wrapper,
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetAlert).not.toHaveBeenCalled();
  });

  it("fetches and returns the alert with its evidence", async () => {
    mockGetAlert.mockResolvedValue(
      alert({
        id: "a-1",
        name: "Dark ships",
        state: "alarm",
        reason: "3 vessels went dark",
        details: { count: 3 },
        source_dataset_ids: ["ds-1"],
      }),
    );
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertDetail("a-1"), {
      wrapper: Wrapper,
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockGetAlert).toHaveBeenCalledWith("a-1");
    const a = result.current.data!;
    expect(a.id).toBe("a-1");
    expect(a.reason).toBe("3 vessels went dark");
    expect(a.details).toEqual({ count: 3 });
    expect(a.source_dataset_ids).toEqual(["ds-1"]);
  });

  it("surfaces getAlert failures as query errors", async () => {
    mockGetAlert.mockRejectedValue(new Error("not found"));
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAlertDetail("a-1"), {
      wrapper: Wrapper,
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("not found");
  });

  it("stops the fast poll once the alert is gone", async () => {
    // Deleting a script cascades its alerts away while this pane is still open.
    // Polling a deleted row can only 404, so an unguarded interval turned one
    // deletion into a 404 every 15s for as long as the reader left it open.
    jest.useFakeTimers();
    try {
      mockGetAlert.mockRejectedValue(Object.assign(new Error("gone"), { status: 404 }));
      const { result } = renderHook(() => useAlertDetail("a-1"), {
        wrapper: createWrapper().Wrapper,
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockGetAlert.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 60);
      });

      expect(mockGetAlert.mock.calls.length).toBe(settled);
    } finally {
      jest.useRealTimers();
    }
  });

  it("keeps polling after an error that is not a deletion", async () => {
    // Only 404 means gone. A blip must not silently freeze the pane.
    jest.useFakeTimers();
    try {
      mockGetAlert.mockRejectedValue(Object.assign(new Error("boom"), { status: 500 }));
      const { result } = renderHook(() => useAlertDetail("a-1"), {
        wrapper: createWrapper().Wrapper,
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockGetAlert.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 30);
      });

      expect(mockGetAlert.mock.calls.length).toBeGreaterThan(settled);
    } finally {
      jest.useRealTimers();
    }
  });

  it("recovers from a transient 404 on the slow re-check, with no remount", async () => {
    // A 404 is not proof of deletion — a route flap during an entmoot restart or
    // a workspace-switch race produces one too. Stopping dead left the pane
    // reading "This alert no longer exists" until the reader navigated away.
    jest.useFakeTimers();
    try {
      mockGetAlert.mockRejectedValue(
        Object.assign(new Error("gone"), { status: 404 }),
      );
      const { result } = renderHook(() => useAlertDetail("a-1"), {
        wrapper: createWrapper().Wrapper,
      });
      await waitFor(() => expect(result.current.isError).toBe(true));

      mockGetAlert.mockResolvedValue(alert({ id: "a-1", state: "ok" }));
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1000 * 60 * 5 + 1000);
      });

      expect(result.current.data?.state).toBe("ok");
    } finally {
      jest.useRealTimers();
    }
  });

  it("recovers at once when the refresh event fires after a 404", async () => {
    // The second recovery route: the pane listens for the same refresh event the
    // list does, so any agent action repairs it rather than leaving it stuck for
    // the whole backoff window.
    mockGetAlert.mockRejectedValue(
      Object.assign(new Error("gone"), { status: 404 }),
    );
    const { result } = renderHook(() => useAlertDetail("a-1"), {
      wrapper: createWrapper().Wrapper,
    });
    await waitFor(() => expect(result.current.isError).toBe(true));

    mockGetAlert.mockResolvedValue(alert({ id: "a-1", state: "ok" }));
    act(() => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });

    await waitFor(() => expect(result.current.data?.state).toBe("ok"));
  });

  it("keeps polling, so an open pane follows a state change it did not cause", async () => {
    // The defect this guards: the pane fetched once and never again, so a
    // detail opened while alarming still read ALARM after a later run declared
    // ok — the reader's own screen contradicting the server.
    jest.useFakeTimers();
    try {
      mockGetAlert.mockResolvedValue(
        alert({ id: "a-1", state: "alarm", reason: "3 vessels stopped" }),
      );
      const { Wrapper } = createWrapper();
      const { result } = renderHook(() => useAlertDetail("a-1"), {
        wrapper: Wrapper,
      });
      await waitFor(() => expect(result.current.data?.state).toBe("alarm"));

      mockGetAlert.mockResolvedValue(
        alert({ id: "a-1", state: "ok", reason: "within normal range" }),
      );
      await act(async () => {
        jest.advanceTimersByTime(1000 * 16);
      });

      await waitFor(() => expect(result.current.data?.state).toBe("ok"));
      expect(result.current.data!.reason).toBe("within normal range");
    } finally {
      jest.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// useAcknowledgeAlert — optimistic feed removal + rollback
// ---------------------------------------------------------------------------

describe("useAcknowledgeAlert", () => {
  const feedKey = alertKeys.feed("ws-1");
  const initialFeed = [
    summary({ id: "a-1", name: "Dark ships", state: "alarm" }),
    summary({ id: "a-2", name: "Loitering", state: "alarm" }),
  ];

  it("calls acknowledgeAlert with the alert id", async () => {
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useAcknowledgeAlert(), {
      wrapper: Wrapper,
    });
    await act(async () => {
      await result.current.mutateAsync("a-1");
    });
    expect(mockAcknowledgeAlert).toHaveBeenCalledWith("a-1");
  });

  it("optimistically drops only the acknowledged alert from the cached feed", async () => {
    let resolveAck!: () => void;
    mockAcknowledgeAlert.mockReturnValue(
      new Promise<void>((resolve) => {
        resolveAck = resolve;
      }),
    );
    const { queryClient, Wrapper } = createWrapper();
    queryClient.setQueryData(feedKey, initialFeed);

    const { result } = renderHook(() => useAcknowledgeAlert(), {
      wrapper: Wrapper,
    });
    act(() => {
      result.current.mutate("a-1");
    });

    await waitFor(() => {
      const cached = queryClient.getQueryData(feedKey) as Array<{ id: string }>;
      expect(cached.map((a) => a.id)).toEqual(["a-2"]);
    });

    await act(async () => {
      resolveAck();
    });
  });

  it("rolls the feed back when the acknowledge fails", async () => {
    mockAcknowledgeAlert.mockRejectedValue(new Error("ack failed"));
    const { queryClient, Wrapper } = createWrapper();
    queryClient.setQueryData(feedKey, initialFeed);

    const { result } = renderHook(() => useAcknowledgeAlert(), {
      wrapper: Wrapper,
    });
    await act(async () => {
      await expect(result.current.mutateAsync("a-1")).rejects.toThrow(
        "ack failed",
      );
    });

    expect(queryClient.getQueryData(feedKey)).toEqual(initialFeed);
  });

  it("invalidates the feed after settling", async () => {
    const { queryClient, Wrapper } = createWrapper();
    queryClient.setQueryData(feedKey, initialFeed);

    const { result } = renderHook(() => useAcknowledgeAlert(), {
      wrapper: Wrapper,
    });
    await act(async () => {
      await result.current.mutateAsync("a-1");
    });

    expect(queryClient.getQueryState(feedKey)!.isInvalidated).toBe(true);
  });

  it("leaves an empty feed cache untouched during optimistic update", async () => {
    const { queryClient, Wrapper } = createWrapper();
    const { result } = renderHook(() => useAcknowledgeAlert(), {
      wrapper: Wrapper,
    });
    await act(async () => {
      await result.current.mutateAsync("a-1");
    });
    // No feed was ever seeded → nothing to remove, no throw.
    expect(queryClient.getQueryData(feedKey)).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// useDeleteAlert — outright delete
// ---------------------------------------------------------------------------

describe("useDeleteAlert", () => {
  it("calls deleteAlert and invalidates all alert queries on success", async () => {
    const { queryClient, Wrapper } = createWrapper();
    queryClient.setQueryData(alertKeys.list("ws-1"), [summary({ id: "a-1" })]);
    queryClient.setQueryData(alertKeys.feed("ws-1"), [summary({ id: "a-1" })]);

    const { result } = renderHook(() => useDeleteAlert(), { wrapper: Wrapper });
    await act(async () => {
      await result.current.mutateAsync("a-1");
    });

    expect(mockDeleteAlert).toHaveBeenCalledWith("a-1");
    expect(queryClient.getQueryState(alertKeys.list("ws-1"))!.isInvalidated).toBe(
      true,
    );
    expect(queryClient.getQueryState(alertKeys.feed("ws-1"))!.isInvalidated).toBe(
      true,
    );
  });

  it("surfaces delete failures as mutation errors", async () => {
    mockDeleteAlert.mockRejectedValue(new Error("delete failed"));
    const { Wrapper } = createWrapper();
    const { result } = renderHook(() => useDeleteAlert(), { wrapper: Wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync("a-1")).rejects.toThrow(
        "delete failed",
      );
    });
    // isError settles on a later render than the mutateAsync rejection, so wait
    // for it (matching the query-error tests above) rather than reading it
    // synchronously — the sync read raced the state update and flaked/failed.
    await waitFor(() => expect(result.current.isError).toBe(true));
  });
});

/**
 * Tests for components/viewports/plan/use-plans.ts
 *
 * Scripts (plans-as-code) now live in a dedicated xylem table with flat REST
 * endpoints, so the hooks are thin wrappers over the xylem client:
 *
 * planKeys — react-query key factory:
 *   all=["plans"], lists(ws)=["plans",ws,"list"],
 *   detail(ws,id)=["plans",ws,"detail",id].
 *
 * usePlanList() — lists scripts for the current workspace:
 * 1. Fetches via client.entmoot.listScripts() (a bare array — no source or
 *    execution-mode filtering anymore).
 * 2. Is disabled (never fetches) when the client has no workspace.
 * 3. Re-fetches when the "fangorn:refresh-datasets" window event fires
 *    (via useInvalidateOnRefresh on planKeys.all).
 *
 * usePlanDetail(scriptId) — loads a single flat script:
 * 4. Is disabled when scriptId is null.
 * 5. Fetches via client.entmoot.getScript(id) and returns the flat script
 *    (no nodes/edges/Arrow decode).
 */

import React from "react";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@fangorn/core";
import {
  planKeys,
  usePlanList,
  usePlanDetail,
  useDatasetPreview,
  useDeleteScript,
  useRunScript,
  useRunDetail,
  useRunStatus,
  useScheduleScript,
  useSaveScriptParams,
  useScriptRuns,
  useUnscheduleScript,
} from "@/components/viewports/plan/use-plans";

// ---------------------------------------------------------------------------
// SDK client boundary mock (network)
// ---------------------------------------------------------------------------

const mockListScripts = jest.fn();
const mockGetScript = jest.fn();
const mockGetExecutionStatus = jest.fn();
const mockGetExecution = jest.fn();
const mockExecuteScript = jest.fn();
const mockDeleteScript = jest.fn();
const mockSaveScript = jest.fn();
const mockSetScriptSchedule = jest.fn();
const mockListExecutions = jest.fn();
const mockGetDatasetData = jest.fn();

// Scripts live in entmoot, and the write verbs are plain REST there. They used to
// be MCP tool invocations against roots-aspen through the gateway, so these tests
// mocked client.gateway.invokeTool and asserted tool names.
const mockClient = {
  workspace: "ws-1" as string | null,
  xylem: {
    getDatasetData: (...args: unknown[]) => mockGetDatasetData(...args),
  },
  entmoot: {
    listExecutions: (...args: unknown[]) => mockListExecutions(...args),
    listScripts: (...args: unknown[]) => mockListScripts(...args),
    getScript: (...args: unknown[]) => mockGetScript(...args),
    executeScript: (...args: unknown[]) => mockExecuteScript(...args),
    deleteScript: (...args: unknown[]) => mockDeleteScript(...args),
    saveScript: (...args: unknown[]) => mockSaveScript(...args),
    setScriptSchedule: (...args: unknown[]) => mockSetScriptSchedule(...args),
    getExecutionStatus: (...args: unknown[]) => mockGetExecutionStatus(...args),
    getExecution: (...args: unknown[]) => mockGetExecution(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  }
  return Wrapper;
}


function script(overrides: Record<string, unknown> & { id: string }) {
  return {
    workspace_id: "ws-1",
    name: "Untitled",
    description: "",
    code: "",
    params: {},
    sdk_scopes: [],
    cron_schedule: null,
    schedule_timezone: "UTC",
    schedule_enabled: false,
    schedule_context: null,
    provenance: null,
    last_execution_id: null,
    last_run_at: null,
    next_run_at: null,
    steps: [],
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockClient.workspace = "ws-1";
  mockListScripts.mockResolvedValue([]);
});

// ---------------------------------------------------------------------------
// planKeys
// ---------------------------------------------------------------------------

describe("planKeys", () => {
  it("builds hierarchical query keys", () => {
    expect(planKeys.all).toEqual(["plans"]);
    expect(planKeys.lists("ws-1")).toEqual(["plans", "ws-1", "list"]);
    expect(planKeys.details("ws-1")).toEqual(["plans", "ws-1", "detail"]);
    expect(planKeys.detail("ws-1", "p-9")).toEqual([
      "plans",
      "ws-1",
      "detail",
      "p-9",
    ]);
  });

  it("does not share cached script keys across workspaces", () => {
    expect(planKeys.detail("ws-1", "same-id")).not.toEqual(
      planKeys.detail("ws-2", "same-id"),
    );
    expect(planKeys.runDetail("ws-1", "exec-1")).not.toEqual(
      planKeys.runDetail("ws-2", "exec-1"),
    );
  });
});

// ---------------------------------------------------------------------------
// usePlanList
// ---------------------------------------------------------------------------

describe("usePlanList", () => {
  it("returns the flat scripts from listScripts", async () => {
    mockListScripts.mockResolvedValue([
      script({ id: "script-1", name: "Daily digest" }),
      script({ id: "script-2", name: "Vessel watch" }),
    ]);

    const { result } = renderHook(() => usePlanList(), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockListScripts).toHaveBeenCalled();
    expect(result.current.data!.map((s) => s.id)).toEqual([
      "script-1",
      "script-2",
    ]);
  });

  it("returns an empty list when there are no scripts", async () => {
    mockListScripts.mockResolvedValue([]);
    const { result } = renderHook(() => usePlanList(), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([]);
  });

  it("does not fetch when there is no workspace", async () => {
    mockClient.workspace = null;
    const { result } = renderHook(() => usePlanList(), {
      wrapper: createWrapper(),
    });
    // enabled=false → stays pending and never calls the API
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockListScripts).not.toHaveBeenCalled();
  });

  it("refetches when the fangorn:refresh-datasets event fires", async () => {
    mockListScripts.mockResolvedValue([script({ id: "script-1" })]);
    const { result } = renderHook(() => usePlanList(), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.data).toHaveLength(1));

    mockListScripts.mockResolvedValue([
      script({ id: "script-1" }),
      script({ id: "script-new" }),
    ]);
    act(() => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });
    await waitFor(() => expect(result.current.data).toHaveLength(2));
    expect(result.current.data!.map((s) => s.id)).toContain("script-new");
  });

  it("surfaces fetch failures as query errors", async () => {
    mockListScripts.mockRejectedValue(new Error("xylem down"));
    const { result } = renderHook(() => usePlanList(), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("xylem down");
  });
});

// ---------------------------------------------------------------------------
// usePlanDetail
// ---------------------------------------------------------------------------

describe("usePlanDetail", () => {
  it("is disabled when scriptId is null", async () => {
    const { result } = renderHook(() => usePlanDetail(null), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetScript).not.toHaveBeenCalled();
  });

  it("fetches and returns the flat script by id", async () => {
    mockGetScript.mockResolvedValue(
      script({
        id: "script-1",
        name: "Vessel Plan",
        code: "fires = data.sources.usa_wildfires()\nfires",
        params: { region: "eu-west-1" },
        sdk_scopes: ["data", "catalog"],
      }),
    );
    const { result } = renderHook(() => usePlanDetail("script-1"), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockGetScript).toHaveBeenCalledWith("script-1");
    const s = result.current.data!;
    expect(s.id).toBe("script-1");
    expect(s.name).toBe("Vessel Plan");
    expect(s.params).toEqual({ region: "eu-west-1" });
    expect(s.sdk_scopes).toEqual(["data", "catalog"]);
  });

  it("surfaces getScript failures as query errors", async () => {
    mockGetScript.mockRejectedValue(new Error("not found"));
    const { result } = renderHook(() => usePlanDetail("script-1"), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect((result.current.error as Error).message).toBe("not found");
  });

  it("stops the fast poll once the script is gone", async () => {
    // A deleted script cannot come back, but panes that name one by id (the
    // alert detail's "declared by" link) stay mounted after the deletion. The
    // 15s interval then re-asked forever, so one delete produced an endless 404
    // stream against entmoot for as long as the pane was open.
    jest.useFakeTimers();
    try {
      mockGetScript.mockRejectedValue(new ApiError("gone", 404));
      const { result } = renderHook(() => usePlanDetail("script-1"), {
        wrapper: createWrapper(),
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockGetScript.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 60);
      });

      expect(mockGetScript.mock.calls.length).toBe(settled);
    } finally {
      jest.useRealTimers();
    }
  });

  it("keeps polling after an error that is not a deletion", async () => {
    // Only 404 means "gone". A blip must not silently stop the pane updating,
    // or a script whose read failed once would never refresh again.
    jest.useFakeTimers();
    try {
      mockGetScript.mockRejectedValue(new ApiError("boom", 500));
      const { result } = renderHook(() => usePlanDetail("script-1"), {
        wrapper: createWrapper(),
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockGetScript.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 30);
      });

      expect(mockGetScript.mock.calls.length).toBeGreaterThan(settled);
    } finally {
      jest.useRealTimers();
    }
  });

  it("recovers from a transient 404 on the slow re-check, with no remount", async () => {
    // A 404 is not proof of deletion — an Envoy route flap during an entmoot
    // restart or a workspace-switch race produces one too. Stopping dead left
    // "Failed to load script" latched until the user navigated away and back.
    jest.useFakeTimers();
    try {
      mockGetScript.mockRejectedValue(new ApiError("gone", 404));
      const { result } = renderHook(() => usePlanDetail("script-1"), {
        wrapper: createWrapper(),
      });
      await waitFor(() => expect(result.current.isError).toBe(true));

      mockGetScript.mockResolvedValue(script({ id: "script-1", name: "Back" }));
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1000 * 60 * 5 + 1000);
      });

      expect(result.current.data?.name).toBe("Back");
    } finally {
      jest.useRealTimers();
    }
  });

  it("recovers at once when the refresh event fires after a 404", async () => {
    // The second recovery route: the detail pane listens for the same
    // refresh-datasets event the list does, so anything the agent does repairs
    // a pane that 404ed instead of leaving it stuck for the backoff window.
    mockGetScript.mockRejectedValue(new ApiError("gone", 404));
    const { result } = renderHook(() => usePlanDetail("script-1"), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));

    mockGetScript.mockResolvedValue(script({ id: "script-1", name: "Back" }));
    act(() => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });

    await waitFor(() => expect(result.current.data?.name).toBe("Back"));
  });
});

// ---------------------------------------------------------------------------
// useRunScript / useRunStatus — follow a launched run to its real outcome
// ---------------------------------------------------------------------------

describe("useRunScript", () => {
  it("submits fire-and-forget and returns the execution id", async () => {
    mockExecuteScript.mockResolvedValue({
      execution_id: "exec-7",
      status: "queued",
    });
    const { result } = renderHook(() => useRunScript(), {
      wrapper: createWrapper(),
    });

    let returned: string | null = null;
    await act(async () => {
      returned = await result.current.mutateAsync({ scriptId: "script-1" });
    });

    expect(mockExecuteScript).toHaveBeenCalledWith("script-1", undefined);
    // The id is what lets the viewport follow the run instead of guessing.
    expect(returned).toBe("exec-7");
  });

  it("returns null when the response carries no execution id", async () => {
    mockExecuteScript.mockResolvedValue({});
    const { result } = renderHook(() => useRunScript(), {
      wrapper: createWrapper(),
    });
    let returned: string | null = "sentinel";
    await act(async () => {
      returned = await result.current.mutateAsync({ scriptId: "script-1" });
    });
    expect(returned).toBeNull();
  });
});

describe("useRunDetail", () => {
  it("loads historical detail from the durable execution record", async () => {
    mockGetExecution.mockResolvedValue({
      id: "exec-1",
      status: "completed",
      output_message: { content: "done" },
    });
    const { result } = renderHook(() => useRunDetail("exec-1"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGetExecution).toHaveBeenCalledWith("exec-1");
    expect(result.current.data?.output_message).toEqual({ content: "done" });
    expect(mockGetExecutionStatus).not.toHaveBeenCalled();
  });
});

describe("useRunStatus", () => {
  it("is idle with no execution id (nothing to follow)", async () => {
    const { result } = renderHook(() => useRunStatus(null), {
      wrapper: createWrapper(),
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetExecutionStatus).not.toHaveBeenCalled();
  });

  it("fetches the run's status by execution id", async () => {
    mockGetExecutionStatus.mockResolvedValue({
      execution_id: "exec-1",
      status: "completed",
      duration_ms: 1234,
    });
    const { result } = renderHook(() => useRunStatus("exec-1"), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGetExecutionStatus).toHaveBeenCalledWith("exec-1");
    expect(result.current.data!.status).toBe("completed");
  });

  it("surfaces a status fetch failure as a query error", async () => {
    mockGetExecutionStatus.mockRejectedValue(new Error("gone"));
    const { result } = renderHook(() => useRunStatus("exec-x"), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
  });

  it("stops the 2s poll once the execution is gone", async () => {
    // This is the fastest poll in the app, so a dead query costs the most here.
    // A gone execution never reaches a terminal status — there is no status at
    // all — so a guard that keys only on `status` re-asked every 2s forever.
    jest.useFakeTimers();
    try {
      mockGetExecutionStatus.mockRejectedValue(new ApiError("gone", 404));
      const { result } = renderHook(() => useRunStatus("exec-1"), {
        wrapper: createWrapper(),
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockGetExecutionStatus.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 60);
      });

      expect(mockGetExecutionStatus.mock.calls.length).toBe(settled);
    } finally {
      jest.useRealTimers();
    }
  });

  it("keeps following a run whose status read merely failed", async () => {
    // Only 404 means gone. A blip must not abandon a run that is still going,
    // or the action bar freezes on "started" — the bug the polling exists for.
    jest.useFakeTimers();
    try {
      mockGetExecutionStatus.mockRejectedValue(new ApiError("boom", 500));
      const { result } = renderHook(() => useRunStatus("exec-1"), {
        wrapper: createWrapper(),
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockGetExecutionStatus.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 10);
      });

      expect(mockGetExecutionStatus.mock.calls.length).toBeGreaterThan(settled);
    } finally {
      jest.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// Write hooks call entmoot REST (no client-side write logic)
// ---------------------------------------------------------------------------

describe("useDeleteScript", () => {
  it("invokes DeleteScript for the script", async () => {
    mockDeleteScript.mockResolvedValue(undefined);
    const { result } = renderHook(() => useDeleteScript(), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await result.current.mutateAsync("script-9");
    });
    expect(mockDeleteScript).toHaveBeenCalledWith("script-9");
  });
});

describe("useUnscheduleScript", () => {
  it("invokes UnscheduleScript for the script", async () => {
    mockSetScriptSchedule.mockResolvedValue({});
    const { result } = renderHook(() => useUnscheduleScript(), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await result.current.mutateAsync("script-9");
    });
    // A null cron IS the unschedule: it turns the schedule off (no grant to
    // revoke — authority is derived from live membership at run time).
    expect(mockSetScriptSchedule).toHaveBeenCalledWith("script-9", null);
  });
});

describe("useScheduleScript", () => {
  it("invokes ScheduleScript with the cron, defaulting to the viewer's zone", async () => {
    mockSetScriptSchedule.mockResolvedValue({});
    const { result } = renderHook(() => useScheduleScript(), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await result.current.mutateAsync({
        scriptId: "script-9",
        cron: "0 9 * * 1-5",
      });
    });
    // Defaults to the BROWSER's zone, not UTC: a UTC-stored cron shown beside a
    // next-run time rendered in local time disagreed by the UTC offset and read
    // as a bug. The scheduler evaluates the cron in this zone.
    expect(mockSetScriptSchedule).toHaveBeenCalledWith(
      "script-9",
      "0 9 * * 1-5",
      Intl.DateTimeFormat().resolvedOptions().timeZone,
    );
  });

  it("passes an explicit timezone through", async () => {
    mockSetScriptSchedule.mockResolvedValue({});
    const { result } = renderHook(() => useScheduleScript(), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await result.current.mutateAsync({
        scriptId: "script-9",
        cron: "0 * * * *",
        timezone: "Europe/London",
      });
    });
    expect(mockSetScriptSchedule).toHaveBeenCalledWith(
      "script-9",
      "0 * * * *",
      "Europe/London",
    );
  });
});

describe("query keys stay well-formed without a workspace", () => {
  /**
   * Every hook builds its cache key from `client.workspace ?? ""`. During the
   * first render after a workspace switch — and on any screen mounted before the
   * client resolves one — that value is null. The keys must still be strings, or
   * react-query silently caches under `[..., null]` and a later real fetch reads
   * a different key than it wrote (a stale-forever pane).
   *
   * These are `enabled: false` paths, so the assertion is that they stay idle
   * without throwing on key construction.
   */
  beforeEach(() => {
    mockClient.workspace = null;
  });

  it("usePlanDetail is idle with no workspace", async () => {
    const { result } = renderHook(() => usePlanDetail("script-1"), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetScript).not.toHaveBeenCalled();
  });

  it("useRunStatus is idle with no workspace", async () => {
    const { result } = renderHook(() => useRunStatus("exec-1"), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetExecutionStatus).not.toHaveBeenCalled();
  });

  it("useScriptRuns is idle with no workspace and no script", async () => {
    const { result } = renderHook(() => useScriptRuns(null), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockListExecutions).not.toHaveBeenCalled();
  });

  it("useRunDetail is idle with no workspace and no run", async () => {
    const { result } = renderHook(() => useRunDetail(null), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetExecution).not.toHaveBeenCalled();
  });

  it("useDatasetPreview fetches no rows until a dataset is chosen", async () => {
    // Opening a run must not pull row data the user never asked to see.
    const { result } = renderHook(() => useDatasetPreview(null), {
      wrapper: createWrapper(),
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(mockGetDatasetData).not.toHaveBeenCalled();
  });

  it("write hooks invalidate string-only keys with no workspace", async () => {
    // Mutations have no `enabled` gate, so a write CAN land before the workspace
    // resolves. Its invalidation must still name the same key shape the reads
    // use, or the pane keeps rendering the pre-write data.
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
    const invalidate = jest.spyOn(queryClient, "invalidateQueries");
    function Wrapper({ children }: { children: React.ReactNode }) {
      return (
        <QueryClientProvider client={queryClient}>
          {children}
        </QueryClientProvider>
      );
    }
    mockExecuteScript.mockResolvedValue({ execution_id: "exec-1" });
    mockDeleteScript.mockResolvedValue(undefined);
    mockSetScriptSchedule.mockResolvedValue({});

    const { result } = renderHook(
      () => ({
        run: useRunScript(),
        remove: useDeleteScript(),
        unschedule: useUnscheduleScript(),
        schedule: useScheduleScript(),
      }),
      { wrapper: Wrapper },
    );

    await act(async () => {
      await result.current.run.mutateAsync({ scriptId: "script-1" });
      await result.current.remove.mutateAsync("script-1");
      await result.current.unschedule.mutateAsync("script-1");
      await result.current.schedule.mutateAsync({
        scriptId: "script-1",
        cron: "0 9 * * *",
      });
    });

    expect(invalidate).toHaveBeenCalled();
    for (const [{ queryKey }] of invalidate.mock.calls as Array<
      [{ queryKey: unknown[] }]
    >) {
      expect(queryKey.every((part) => typeof part === "string")).toBe(true);
    }
  });

  it("planKeys build string-only keys from a null workspace", () => {
    // Guards the `?? ""` on every key factory: a null must never reach the key.
    for (const key of [
      planKeys.detail("", "script-1"),
      planKeys.runs("", "script-1"),
      planKeys.run("", "exec-1"),
      planKeys.preview("", "ds-1"),
    ]) {
      expect(key.every((part) => typeof part === "string")).toBe(true);
    }
  });
});

describe("useScriptRuns", () => {
  it("stops its fast poll once the script is gone", async () => {
    // The run history is keyed by script_id, so a deleted script's history 404s
    // too — this one had no guard and re-asked every 10s for as long as the pane
    // stayed open.
    jest.useFakeTimers();
    try {
      mockListExecutions.mockRejectedValue(new ApiError("gone", 404));
      const { result } = renderHook(() => useScriptRuns("script-1"), {
        wrapper: createWrapper(),
      });
      await waitFor(() => expect(result.current.isError).toBe(true));
      const settled = mockListExecutions.mock.calls.length;

      await act(async () => {
        jest.advanceTimersByTime(1000 * 60);
      });

      expect(mockListExecutions.mock.calls.length).toBe(settled);
    } finally {
      jest.useRealTimers();
    }
  });
});

describe("usePlanList normalizes a non-array payload", () => {
  it("returns [] when the client hands back something that is not a list", async () => {
    // `(scripts || [])` downstream catches null but NOT an object, which then
    // throws `.filter is not a function` mid-render. Normalizing at the
    // boundary is what keeps every consumer safe.
    mockClient.workspace = "ws-1";
    mockListScripts.mockResolvedValue({ items: [] } as unknown as never);
    const { result } = renderHook(() => usePlanList(), {
      wrapper: createWrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// useSaveScriptParams — write parameter DEFAULTS back to the row
// ---------------------------------------------------------------------------
//
// A per-run override reaches only the run it launched; a scheduled run reads
// what is stored. The endpoint replaces content, so:
//
// 1. Every other field goes back unchanged and the schedule endpoint is never
//    touched (a live cron must survive a params save).
// 2. Those other fields come from a FRESH read, not the rendered copy — the
//    agent can edit the code from chat inside the poll window.
// 3. `params` is the user's EDITS applied onto that fresh read, not the rendered
//    set echoed back, so a key the agent added survives and one it removed is
//    not resurrected.
// 4. On success the script's detail and the list are invalidated.

function renderSave() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const invalidate = jest.spyOn(queryClient, "invalidateQueries");
  const { result } = renderHook(() => useSaveScriptParams(), {
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  });
  return { result, invalidate };
}

describe("useSaveScriptParams", () => {
  const stored = (overrides: Record<string, unknown> = {}) =>
    script({
      id: "script-1",
      name: "Vessel Plan",
      description: "Tracks dark vessels",
      code: "fires = data.sources.usa_wildfires()\nfires",
      params: { limit: 100 },
      version: "0.2.0",
      cron_schedule: "0 12 * * *",
      schedule_enabled: true,
      ...overrides,
    });

  beforeEach(() => {
    mockGetScript.mockResolvedValue(stored());
    mockSaveScript.mockResolvedValue(stored());
  });

  it("stores the new params and leaves the schedule alone", async () => {
    const { result } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        script: stored() as never,
        params: { limit: 25 },
      });
    });

    expect(mockSaveScript).toHaveBeenCalledWith({
      id: "script-1",
      name: "Vessel Plan",
      description: "Tracks dark vessels",
      code: "fires = data.sources.usa_wildfires()\nfires",
      params: { limit: 25 },
      version: "0.2.0",
      provenance: null,
    });
    expect(mockSetScriptSchedule).not.toHaveBeenCalled();
  });

  it("sends the code from a fresh read, not the copy the pane rendered", async () => {
    // The clobber this closes: the endpoint replaces content, so echoing back a
    // cached body reverts whatever the agent wrote during the 15s poll window.
    mockGetScript.mockResolvedValue(stored({ code: "AGENT EDIT\n" }));
    const { result } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        script: stored({ code: "STALE\n" }) as never,
        params: { limit: 25 },
      });
    });

    expect(mockGetScript).toHaveBeenCalledWith("script-1");
    expect(mockSaveScript).toHaveBeenCalledWith(
      expect.objectContaining({ code: "AGENT EDIT\n", params: { limit: 25 } }),
    );
  });

  it("keeps a param key the agent ADDED inside the poll window", async () => {
    // The fresh read protected every field EXCEPT the one this hook writes:
    // `params` went back as the whole rendered set, so a key the agent added
    // from chat while the pane was open was deleted by a user who edited an
    // unrelated value — the same wholesale clobber, just on params.
    mockGetScript.mockResolvedValue(
      stored({ params: { limit: 100, threshold: 3 } }),
    );
    const { result } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        // What the pane rendered, and therefore submits: no `threshold`.
        script: stored({ params: { limit: 100 } }) as never,
        params: { limit: 25 },
      });
    });

    expect(mockSaveScript).toHaveBeenCalledWith(
      expect.objectContaining({ params: { limit: 25, threshold: 3 } }),
    );
  });

  it("does not resurrect a param key the agent REMOVED", async () => {
    // The mirror case: the pane still renders (and submits) a key the agent has
    // since dropped, unedited. Echoing it back re-created it.
    mockGetScript.mockResolvedValue(stored({ params: { limit: 100 } }));
    const { result } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        script: stored({
          params: { limit: 100, region: "eu-west-1" },
        }) as never,
        params: { limit: 25, region: "eu-west-1" },
      });
    });

    expect(mockSaveScript).toHaveBeenCalledWith(
      expect.objectContaining({ params: { limit: 25 } }),
    );
  });

  it("still stores an edit to a key the agent removed", async () => {
    // Genuine conflict: the user changed a value the agent deleted. An explicit
    // edit is intent, so it lands rather than being dropped without a word.
    mockGetScript.mockResolvedValue(stored({ params: {} }));
    const { result } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        script: stored({ params: { limit: 100 } }) as never,
        params: { limit: 25 },
      });
    });

    expect(mockSaveScript).toHaveBeenCalledWith(
      expect.objectContaining({ params: { limit: 25 } }),
    );
  });

  it("does not write at all when the fresh read fails", async () => {
    // Failing the save is the safe outcome: falling back to the stale copy is
    // exactly the clobber the read exists to prevent.
    mockGetScript.mockRejectedValue(new Error("read failed"));
    const { result } = renderSave();

    await act(async () => {
      await expect(
        result.current.mutateAsync({
          script: stored() as never,
          params: { limit: 25 },
        }),
      ).rejects.toThrow("read failed");
    });

    expect(mockSaveScript).not.toHaveBeenCalled();
  });

  it("invalidates the saved script's detail and the list", async () => {
    const { result, invalidate } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        script: stored() as never,
        params: { limit: 25 },
      });
    });

    const keys = invalidate.mock.calls.map(([arg]) => arg!.queryKey);
    expect(keys).toEqual([
      planKeys.detail("ws-1", "script-1"),
      planKeys.lists("ws-1"),
    ]);
  });

  it("invalidates string-only keys when no workspace has resolved yet", async () => {
    // Mutations have no `enabled` gate, so a save CAN land before the client
    // knows its workspace. A null in the key would invalidate a key nothing
    // ever wrote, leaving the pane on the pre-write values.
    mockClient.workspace = null;
    const { result, invalidate } = renderSave();

    await act(async () => {
      await result.current.mutateAsync({
        script: stored() as never,
        params: { limit: 25 },
      });
    });

    for (const [arg] of invalidate.mock.calls) {
      expect(arg!.queryKey!.every((part) => typeof part === "string")).toBe(
        true,
      );
    }
  });

  it("surfaces a rejected save to the caller", async () => {
    mockSaveScript.mockRejectedValue(new Error("Params were rejected"));
    const { result, invalidate } = renderSave();

    await act(async () => {
      await expect(
        result.current.mutateAsync({
          script: stored() as never,
          params: { limit: 25 },
        }),
      ).rejects.toThrow("Params were rejected");
    });

    // Nothing was stored, so nothing may be re-read as if it had been.
    expect(invalidate).not.toHaveBeenCalled();
  });
});

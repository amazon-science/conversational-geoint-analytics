/**
 * Contract under test (hooks/use-workspace-events.tsx):
 *
 * - useWorkspaceEvents(workspaceId):
 *   - Does nothing when workspaceId is undefined (no stream opened).
 *   - Connects only once the active-workspace store matches the route
 *     workspace: the SDK scopes its session token (and workspace header) from
 *     that store, and entmoot 403s a stream whose token names a different
 *     workspace, so an early connect is a guaranteed rejection.
 *   - Opens client.entmoot.streamWorkspaceEvents(workspaceId, signal,
 *     { types: "scheduled_execution_completed", idleTimeoutMs }) — the idle
 *     watchdog (longer than the server's 15s heartbeat) turns a silently
 *     stalled connection into a failure, so the reconnect below runs.
 *     Alerts are NOT streamed —
 *     a monitor's state is a server-owned xylem row and the notification feed
 *     is a derived view the bell polls; there is no per-firing alert event.
 *   - For each SSE frame with data, looks up a handler via
 *     getEventHandler(event.type) and, if one exists, drives it against the
 *     message store (getState / setState). Frames with no data, or event types
 *     with no registered handler, are skipped without crashing the loop.
 *   - A throwing handler is caught (warns) and does not break the stream.
 *   - On stream failure (non-abort), reconnects after 3 seconds.
 *   - On unmount, aborts the stream and cancels any pending reconnect.
 *
 * - markNotifReadPersist(id): records the id in localStorage under
 *   "fangorn:read-notifications", keeping at most the last 200 ids; a
 *   storage error (quota, private mode) is logged, never thrown.
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import {
  useWorkspaceEvents,
  markNotifReadPersist,
} from "@/hooks/use-workspace-events";
import { getEventHandler } from "@/lib/store/message/event-handler-registry";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { STREAM_IDLE_TIMEOUT_MS } from "@/lib/store/message/sse-abort";

// --- Boundary mocks: SDK stream + handler registry ---

const mockStreamWorkspaceEvents = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    entmoot: {
      streamWorkspaceEvents: (...args: unknown[]) =>
        mockStreamWorkspaceEvents(...args),
    },
  }),
}));

// Route through a controllable registry so the test asserts *dispatch*, not
// the concrete side-effects of any one handler.
jest.mock("@/lib/store/message/event-handler-registry", () => ({
  getEventHandler: jest.fn(),
}));

const READ_NOTIFS_KEY = "fangorn:read-notifications";

/** Async-iterable SSE stream stub. `endless` keeps the connection open. */
function makeStream(
  frames: Array<{ data?: unknown }>,
  opts: { endless?: boolean; throwAfter?: Error } = {},
) {
  return (async function* () {
    for (const frame of frames) {
      yield frame;
    }
    if (opts.throwAfter) throw opts.throwAfter;
    if (opts.endless) await new Promise(() => {}); // stay open forever
  })();
}

/**
 * Give the effect a macrotask to act before asserting that it did not.
 * `waitFor` cannot express this: wrapping a negative assertion resolves on the
 * first tick, so it checks no more than a bare `expect` would.
 */
async function letItTry() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function completedFrame(overrides: Record<string, unknown> = {}) {
  return {
    data: {
      type: "scheduled_execution_completed",
      response_id: "exec-1",
      source_id: "plan-1",
      status: "failed",
      timestamp: "2026-07-07T00:00:00Z",
      ...overrides,
    },
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  useMessageStore.setState({ notifications: [] });
  // The workspace the layout has resolved — the stream's connect gate. Tests
  // that exercise the gate itself override this.
  useWorkspaceStore.setState({ activeWorkspaceId: "ws-1", activeWorkspace: null });
  (getEventHandler as jest.Mock).mockReturnValue(jest.fn());
  jest.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe("useWorkspaceEvents", () => {
  it("does not open a stream without a workspaceId", () => {
    renderHook(() => useWorkspaceEvents(undefined));
    expect(mockStreamWorkspaceEvents).not.toHaveBeenCalled();
  });

  it("waits for the active-workspace store to resolve before the first connect", async () => {
    // Workspace entry order: the layout mounts (store still empty) and only
    // fills the store once the workspace query resolves. Connecting in that
    // window sends a token scoped to the user's default workspace, which
    // entmoot rejects with 403.
    useWorkspaceStore.setState({ activeWorkspaceId: null, activeWorkspace: null });
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream([], { endless: true }),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    await letItTry();
    expect(mockStreamWorkspaceEvents).not.toHaveBeenCalled();
    expect(getEventHandler).not.toHaveBeenCalled();

    act(() => {
      useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
    });

    await waitFor(() =>
      expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1),
    );
    expect(mockStreamWorkspaceEvents.mock.calls[0][0]).toBe("ws-1");

    unmount();
  });

  it("does not connect while the store still holds the previous workspace", async () => {
    useWorkspaceStore.setState({ activeWorkspaceId: "ws-previous" });
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream([], { endless: true }),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-2"));

    await letItTry();
    expect(mockStreamWorkspaceEvents).not.toHaveBeenCalled();
    expect(getEventHandler).not.toHaveBeenCalled();

    unmount();
  });

  it("subscribes with the workspace id, an abort signal, and only the scheduled-completion type filter", async () => {
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream([], { endless: true }),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    await waitFor(() =>
      expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1),
    );
    const [wsId, signal, options] = mockStreamWorkspaceEvents.mock.calls[0];
    expect(wsId).toBe("ws-1");
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);
    // No "alert_triggered" — alerts are not streamed anymore.
    expect(options).toEqual({
      types: "scheduled_execution_completed",
      idleTimeoutMs: STREAM_IDLE_TIMEOUT_MS,
    });
    // The watchdog must outlast the server's 15s heartbeat.
    expect(options.idleTimeoutMs).toBeGreaterThan(15_000);

    unmount();
    // Cleanup must abort the in-flight stream.
    expect(signal.aborted).toBe(true);
  });

  it("routes each framed event to its registered handler, driven against the message store", async () => {
    const handler = jest.fn();
    (getEventHandler as jest.Mock).mockReturnValue(handler);
    const frame = completedFrame();
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream([frame], { endless: true }),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    await waitFor(() => expect(handler).toHaveBeenCalledTimes(1));
    // Looked up by the event's type.
    expect(getEventHandler).toHaveBeenCalledWith("scheduled_execution_completed");
    // Driven against the message store's get/set and the raw event.
    expect(handler).toHaveBeenCalledWith(
      useMessageStore.getState,
      useMessageStore.setState,
      frame.data,
    );

    unmount();
  });

  it("skips frames without data and event types that have no handler, and still processes later frames", async () => {
    const handler = jest.fn();
    (getEventHandler as jest.Mock).mockImplementation((type: string) =>
      type === "scheduled_execution_completed" ? handler : null,
    );
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream(
        [
          { data: undefined },
          { data: { type: "some_unhandled_type", id: "x" } },
          completedFrame({ response_id: "exec-after" }),
        ],
        { endless: true },
      ),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    // The handled frame AFTER the skipped ones is still routed.
    await waitFor(() => expect(handler).toHaveBeenCalledTimes(1));
    expect(handler).toHaveBeenCalledWith(
      useMessageStore.getState,
      useMessageStore.setState,
      expect.objectContaining({ response_id: "exec-after" }),
    );
    // The loop never hit the disconnect/error path.
    expect(console.warn).not.toHaveBeenCalled();

    unmount();
  });

  it("swallows a throwing handler without breaking the stream", async () => {
    const handler = jest
      .fn()
      .mockImplementationOnce(() => {
        throw new Error("handler blew up");
      })
      .mockImplementation(() => {});
    (getEventHandler as jest.Mock).mockReturnValue(handler);
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream(
        [completedFrame({ response_id: "a" }), completedFrame({ response_id: "b" })],
        { endless: true },
      ),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    // Both frames dispatched despite the first handler throwing.
    await waitFor(() => expect(handler).toHaveBeenCalledTimes(2));
    expect(console.warn).toHaveBeenCalled();

    unmount();
  });

  it("reconnects 3 seconds after the stream drops with a non-abort error", async () => {
    jest.useFakeTimers();
    mockStreamWorkspaceEvents
      .mockImplementationOnce(() =>
        makeStream([], { throwAfter: new Error("network reset") }),
      )
      .mockImplementation(() => makeStream([], { endless: true }));

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    // Let the first (failing) stream run to completion.
    await jest.advanceTimersByTimeAsync(0);
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1);

    // Not yet at the reconnect delay.
    await jest.advanceTimersByTimeAsync(2999);
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1);

    await jest.advanceTimersByTimeAsync(1);
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(2);

    unmount();
  });

  it("does not reconnect after an abort (unmount) even if a reconnect was pending", async () => {
    jest.useFakeTimers();
    mockStreamWorkspaceEvents.mockImplementation(() => makeStream([]));

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    // Stream ends immediately -> reconnect timer scheduled.
    await jest.advanceTimersByTimeAsync(0);
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1);

    unmount();

    await jest.advanceTimersByTimeAsync(10000);
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1);
  });

  it("swallows AbortError without warning or reconnecting", async () => {
    jest.useFakeTimers();
    mockStreamWorkspaceEvents.mockImplementation(() =>
      makeStream([], {
        throwAfter: new DOMException("aborted", "AbortError"),
      }),
    );

    const { unmount } = renderHook(() => useWorkspaceEvents("ws-1"));

    await jest.advanceTimersByTimeAsync(0);
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1);

    await jest.advanceTimersByTimeAsync(10000);
    // AbortError path returns before scheduling a reconnect.
    expect(mockStreamWorkspaceEvents).toHaveBeenCalledTimes(1);
    expect(console.warn).not.toHaveBeenCalled();

    unmount();
  });
});

describe("markNotifReadPersist", () => {
  it("persists read ids to localStorage cumulatively", () => {
    markNotifReadPersist("alert-1");
    markNotifReadPersist("alert-2");

    const stored = JSON.parse(localStorage.getItem(READ_NOTIFS_KEY)!);
    expect(stored).toEqual(["alert-1", "alert-2"]);
  });

  it("does not duplicate an id marked read twice", () => {
    markNotifReadPersist("alert-1");
    markNotifReadPersist("alert-1");

    const stored = JSON.parse(localStorage.getItem(READ_NOTIFS_KEY)!);
    expect(stored).toEqual(["alert-1"]);
  });

  it("recovers from a corrupt stored list instead of throwing", () => {
    // Unparseable storage must not make marking a notification read fail — the
    // bell would then be stuck showing an unread badge forever.
    localStorage.setItem(READ_NOTIFS_KEY, "{not json");

    markNotifReadPersist("alert-1");

    expect(JSON.parse(localStorage.getItem(READ_NOTIFS_KEY)!)).toEqual([
      "alert-1",
    ]);
  });

  it("does not throw when storage rejects the write", () => {
    const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
    const setItem = jest
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new DOMException("denied", "SecurityError");
      });
    try {
      expect(() => markNotifReadPersist("alert-1")).not.toThrow();
    } finally {
      setItem.mockRestore();
      errorSpy.mockRestore();
    }
  });

  it("caps persisted ids at the most recent 200", () => {
    for (let i = 0; i < 205; i++) {
      markNotifReadPersist(`alert-${i}`);
    }

    const stored = JSON.parse(localStorage.getItem(READ_NOTIFS_KEY)!);
    expect(stored).toHaveLength(200);
    // Oldest ids are evicted, newest retained.
    expect(stored).not.toContain("alert-0");
    expect(stored).not.toContain("alert-4");
    expect(stored).toContain("alert-5");
    expect(stored).toContain("alert-204");
  });
});

/**
 * Race condition tests for UI bug fixes.
 *
 * These test concurrent state transitions that can occur in production
 * when users switch workspaces, chats, or interact during streaming.
 */

import { useChatUIStore } from "@/lib/store/chat-ui-slice";

jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock("@/lib/services/notification-service", () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock("@/lib/store/citation-slice", () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));

let useMessageStore = null;

beforeAll(async () => {
  const mod = await import("@/lib/store/message/message-slice");
  useMessageStore = mod.useMessageStore;
});

// ===========================================================================
// #167 — workspace switch during active stream
// ===========================================================================

describe("#167 race: clearMessages while stream is active", () => {
  beforeEach(() => {
    useMessageStore.setState({
      messages: {
        "msg-1": {
          message_id: "msg-1",
          chat_id: "chat-1",
          kind: "response",
          parts: [{ part_kind: "text", content: "streaming..." }],
          parent_id: null,
          timestamp: new Date().toISOString(),
        } as any,
      },
      messagesByChat: { "chat-1": ["msg-1"] },
      activeMessagePath: { "chat-1": ["msg-1"] },
      isStreaming: true,
      currentStreamingId: "msg-1",
    });
  });

  it("clearMessages resets isStreaming even when a stream was active", () => {
    useMessageStore.getState().clearMessages();

    const state = useMessageStore.getState();
    expect(state.isStreaming).toBe(false);
    expect(state.currentStreamingId).toBeNull();
    expect(Object.keys(state.messages)).toHaveLength(0);
  });

  it("appendToMessage is safe after clearMessages (no-op, no crash)", () => {
    useMessageStore.getState().clearMessages();

    // Simulate a stale streaming event arriving after cleanup
    expect(() => {
      useMessageStore.getState().appendToMessage("msg-1", "late content");
    }).not.toThrow();

    // Message should still not exist
    expect(useMessageStore.getState().messages["msg-1"]).toBeUndefined();
  });

  it("updateMessageStatus is safe after clearMessages", () => {
    useMessageStore.getState().clearMessages();

    expect(() => {
      useMessageStore.getState().updateMessageStatus("msg-1", "complete");
    }).not.toThrow();
  });
});

describe("#167 race: clearChatState during active artifacts", () => {
  beforeEach(() => {
    useChatUIStore.setState({
      activeArtifactId: "art-1",
      artifacts: [{
        id: "art-1",
        title: "Report",
        content: "# WIP",
        type: "markdown",
        version: 1,
        persisted: false,
        chatId: "chat-1",
      }],
    });
  });

  it("clearChatState + addArtifact from stale stream doesn't resurrect state", () => {
    useChatUIStore.getState().clearChatState();

    // Stale event from previous workspace tries to add an artifact
    useChatUIStore.getState().addArtifact({
      id: "art-stale",
      title: "Stale",
      content: "",
      type: "markdown",
      version: 1,
      persisted: false,
      chatId: "chat-1",
    });

    // The artifact was added (the store doesn't know about workspace
    // scoping), but the cleared selection must not come back.
    const state = useChatUIStore.getState();
    expect(state.activeArtifactId).toBe("art-stale");
    expect(state.artifacts.map((a) => a.id)).toEqual(["art-stale"]);
  });
});

// ===========================================================================
// #158 race: rapid chat switching during active stream
// ===========================================================================

describe("#158 race: streaming status tracks correctly through chat switches", () => {
  beforeEach(() => {
    useMessageStore.setState({
      messages: {
        "msg-a": { message_id: "msg-a", chat_id: "chat-A", kind: "response", parts: [], parent_id: null, timestamp: "" } as any,
        "msg-b": { message_id: "msg-b", chat_id: "chat-B", kind: "response", parts: [], parent_id: null, timestamp: "" } as any,
      },
      isStreaming: true,
      currentStreamingId: "msg-a",
    });
  });

  function streamingForChat(chatId: string): boolean {
    const state = useMessageStore.getState();
    return !!(
      state.isStreaming &&
      state.currentStreamingId &&
      state.messages[state.currentStreamingId]?.chat_id === chatId
    );
  }

  it("chat-A is streaming, chat-B is not", () => {
    expect(streamingForChat("chat-A")).toBe(true);
    expect(streamingForChat("chat-B")).toBe(false);
  });

  it("interruptStream leaves streaming state to the terminal event (#615)", () => {
    // Stop only REQUESTS cancellation; response_end(status="cancelled") is
    // the authoritative terminal that clears streaming state. With no
    // terminal event yet, chat-A still owns its stream.
    useMessageStore.getState().interruptStream();

    expect(streamingForChat("chat-A")).toBe(true);
    expect(streamingForChat("chat-B")).toBe(false);
  });

  it("new stream in chat-B correctly transfers ownership", () => {
    // Simulate chat-A stream completing and chat-B starting
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: "msg-b",
    });

    expect(streamingForChat("chat-A")).toBe(false);
    expect(streamingForChat("chat-B")).toBe(true);
  });
});

// ===========================================================================
// #166 race: interruptStream during pending state
// ===========================================================================

describe("#166 race: interrupt during pending generation", () => {
  it("interruptStream before an execution id exists defers the cancel (#615)", async () => {
    const sseAbort = await import("@/lib/store/message/sse-abort");
    sseAbort.clearStreamState();
    const cancelExecution = jest.fn().mockResolvedValue(undefined);
    sseAbort.setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: null,
      phase: "submitting",
      client: { entmoot: { cancelExecution } } as any,
    });
    useMessageStore.setState({
      isStreaming: false,
      currentStreamingId: null,
      pendingChatId: "chat-1",
      pendingContent: "Hello",
      pendingParentId: null,
    });

    useMessageStore.getState().interruptStream();

    // Never cancels with an empty id and never clears pending state — the
    // submission-return path cancels the real execution and the terminal
    // event owns local cleanup.
    expect(cancelExecution).not.toHaveBeenCalled();
    expect(sseAbort.getStreamControl("chat-1")).toMatchObject({
      cancelRequested: true,
    });
    const state = useMessageStore.getState();
    expect(state.pendingChatId).toBe("chat-1");
    sseAbort.clearStreamState();
  });

  it("interruptStream is idempotent (safe to call twice)", () => {
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: "msg-1",
      messages: {
        "msg-1": { message_id: "msg-1", chat_id: "chat-1", kind: "response", parts: [], parent_id: null, timestamp: "" } as any,
      },
    });

    expect(() => {
      useMessageStore.getState().interruptStream();
      useMessageStore.getState().interruptStream();
    }).not.toThrow();

    // No terminal event has arrived, so streaming state is untouched (#615).
    expect(useMessageStore.getState().isStreaming).toBe(true);
  });
});

// ===========================================================================
// #188 race: double set_active_dataset
// ===========================================================================

describe("#188 race: rapid set_active_dataset calls", () => {
  it("dispatches one event per call without accumulating listeners", async () => {
    const events: CustomEvent[] = [];
    const handler = ((e: CustomEvent) => events.push(e)) as EventListener;
    window.addEventListener("fangorn:invalidate-dataset-data" as any, handler);

    const { handleUIAction } = await import("@/lib/store/ui-action-handler");

    // Fire twice rapidly
    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "ds-1" } });
    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "ds-2" } });

    expect(events).toHaveLength(2);
    expect(events[0].detail.datasetId).toBe("ds-1");
    expect(events[1].detail.datasetId).toBe("ds-2");

    window.removeEventListener("fangorn:invalidate-dataset-data" as any, handler);
  });

  it("empty dataset_id is ignored (no event dispatched)", async () => {
    const events: Event[] = [];
    const handler = (e: Event) => events.push(e);
    window.addEventListener("fangorn:invalidate-dataset-data" as any, handler);

    const { handleUIAction } = await import("@/lib/store/ui-action-handler");
    handleUIAction({ action: "set_active_dataset", params: { dataset_id: "" } });

    expect(events).toHaveLength(0);

    window.removeEventListener("fangorn:invalidate-dataset-data" as any, handler);
  });
});

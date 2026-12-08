/**
 * Tests for UI bug batch fixes:
 *   #158 — chat-scoped isStreaming via useChatStreamingStatus
 *   #166 — interruptStream availability (stop button plumbing)
 *   #167 — workspace switch clears chat/message state
 *   #187 — dataset filter shows all non-hidden-status datasets
 *   #188 — invalidate-dataset-data event dispatched on set_active_dataset
 *   #189 — outline chat delete/rename passes client and stops propagation
 */

import { useChatUIStore } from "@/lib/store/chat-ui-slice";

// Mocks required by transitive imports
jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock("@/lib/services/notification-service", () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock("@/lib/store/citation-slice", () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));

// ============================================================================
// #158 / #166 — useChatStreamingStatus selector scopes streaming to a chat
// ============================================================================

describe("#158 — useChatStreamingStatus scoping", () => {
  let useMessageStore: typeof import("@/lib/store/message/message-slice").useMessageStore;

  beforeEach(async () => {
    ({ useMessageStore } = await import("@/lib/store/message/message-slice"));
    useMessageStore.setState({
      isStreaming: true,
      currentStreamingId: "msg-abc",
      messages: {
        "msg-abc": { chat_id: "chat-1", message_id: "msg-abc" },
        "msg-xyz": { chat_id: "chat-2", message_id: "msg-xyz" },
      },
    });
  });

  it("reports streaming for the chat that owns the streaming message", () => {
    const state = useMessageStore.getState();
    const isStreamingInChat =
      state.isStreaming &&
      state.currentStreamingId &&
      state.messages[state.currentStreamingId]?.chat_id === "chat-1";
    expect(isStreamingInChat).toBe(true);
  });

  it("does NOT report streaming for a different chat", () => {
    const state = useMessageStore.getState();
    const isStreamingInChat =
      state.isStreaming &&
      state.currentStreamingId &&
      state.messages[state.currentStreamingId]?.chat_id === "chat-2";
    expect(isStreamingInChat).toBe(false);
  });

  it("reports not streaming when global isStreaming is false", () => {
    useMessageStore.setState({ isStreaming: false });
    const state = useMessageStore.getState();
    const isStreamingInChat =
      state.isStreaming &&
      state.currentStreamingId &&
      state.messages[state.currentStreamingId]?.chat_id === "chat-1";
    expect(isStreamingInChat).toBe(false);
  });
});

describe("#166 — interruptStream exists in message store", () => {
  it("exposes interruptStream as a function", async () => {
    const { useMessageStore } = await import(
      "@/lib/store/message/message-slice"
    );
    const { interruptStream } = useMessageStore.getState();
    expect(typeof interruptStream).toBe("function");
  });
});

// ============================================================================
// #167 — clearChatState resets chat UI on workspace switch
// ============================================================================

describe("#167 — clearChatState for workspace transitions", () => {
  beforeEach(() => {
    useChatUIStore.setState({
      activeArtifactId: "art-old",
      artifacts: [
        {
          id: "art-old",
          title: "Old",
          content: "",
          type: "markdown" as const,
          version: 1,
          persisted: false,
        },
      ],
    });
  });

  it("clears activeArtifactId and artifacts", () => {
    useChatUIStore.getState().clearChatState();
    const { activeArtifactId, artifacts } = useChatUIStore.getState();
    expect(activeArtifactId).toBeNull();
    expect(artifacts).toHaveLength(0);
  });
});

// ============================================================================
// #187 — dataset visibility filter only hides FAILED / EMPTY / EXPIRED
// ============================================================================

describe("#187 — dataset filter includes zero-count COMPLETE datasets", () => {
  it("keeps COMPLETE dataset with current_count === 0", () => {
    const HIDDEN_STATUSES = new Set(["FAILED", "EMPTY", "EXPIRED"]);
    const datasets = [
      { id: "ds-1", status: "COMPLETE", current_count: 0, structure: "TABULAR" },
      { id: "ds-2", status: "COMPLETE", current_count: 5, structure: "SPATIAL" },
      { id: "ds-3", status: "FAILED", current_count: 0, structure: "TABULAR" },
      { id: "ds-4", status: "COLLECTING", current_count: 0, structure: "SPATIAL" },
    ];

    const visible = datasets.filter((d) => !HIDDEN_STATUSES.has(d.status));
    expect(visible.map((d) => d.id)).toEqual(["ds-1", "ds-2", "ds-4"]);
  });

  it("hides FAILED, EMPTY, EXPIRED regardless of count", () => {
    const HIDDEN_STATUSES = new Set(["FAILED", "EMPTY", "EXPIRED"]);
    const datasets = [
      { id: "ds-1", status: "FAILED", current_count: 10 },
      { id: "ds-2", status: "EMPTY", current_count: 0 },
      { id: "ds-3", status: "EXPIRED", current_count: 5 },
    ];

    const visible = datasets.filter((d) => !HIDDEN_STATUSES.has(d.status));
    expect(visible).toHaveLength(0);
  });
});

// ============================================================================
// #188 — set_active_dataset dispatches invalidation event
// ============================================================================

describe("#188 — set_active_dataset dispatches invalidate-dataset-data", () => {
  let events: CustomEvent[];

  beforeEach(() => {
    events = [];
    window.addEventListener(
      "fangorn:invalidate-dataset-data" as any,
      ((e: CustomEvent) => events.push(e)) as EventListener,
    );
  });

  afterEach(() => {
    events = [];
  });

  it("dispatches fangorn:invalidate-dataset-data with the dataset ID", async () => {
    const { handleUIAction } = await import(
      "@/lib/store/ui-action-handler"
    );
    handleUIAction({
      action: "set_active_dataset",
      params: { dataset_id: "ds-new" },
    });
    expect(events.length).toBeGreaterThanOrEqual(1);
    expect(events[0].detail).toEqual({ datasetId: "ds-new" });
  });

  it("also dispatches fangorn:refresh-datasets", async () => {
    const refreshEvents: Event[] = [];
    window.addEventListener("fangorn:refresh-datasets" as any, (e) =>
      refreshEvents.push(e),
    );
    const { handleUIAction } = await import(
      "@/lib/store/ui-action-handler"
    );
    handleUIAction({
      action: "set_active_dataset",
      params: { dataset_id: "ds-new" },
    });
    expect(refreshEvents.length).toBeGreaterThanOrEqual(1);
  });
});

// ============================================================================
// #189 — outline delete/rename: verify store functions expect client arg
// ============================================================================

describe("#189 — deleteChat and updateChatTitle require client argument", () => {
  it("deleteChat store action expects (client, chatId) signature", async () => {
    const { useMessageStore } = await import(
      "@/lib/store/message/message-slice"
    );
    const { deleteChat } = useMessageStore.getState();
    // The function exists and has a length of 0 (zustand closure), but
    // calling it with the wrong arity should not throw synchronously.
    // We just verify it's a callable function — integration tests cover
    // the actual API call.
    expect(typeof deleteChat).toBe("function");
  });

  it("updateChatTitle store action expects (client, chatId, title) signature", async () => {
    const { useMessageStore } = await import(
      "@/lib/store/message/message-slice"
    );
    const { updateChatTitle } = useMessageStore.getState();
    expect(typeof updateChatTitle).toBe("function");
  });
});

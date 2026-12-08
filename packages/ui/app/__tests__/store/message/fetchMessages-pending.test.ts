/**
 * Regression test for the optimistic pending message disappearing on refetch.
 *
 *   The optimistic user message is inserted client-side at send time with a
 *   temporary `pending-*` id and does not persist to chat history until the
 *   server assigns a real id at response_start. If a `fetchMessages` refetch
 *   races the submit, the empty/earlier backend response would wipe the
 *   just-typed message and the chat appears to swallow it.
 *
 *   See chat-slice.ts fetchMessages: pending-* ids are detected and appended
 *   to the rebuilt path so they survive refetch.
 */

jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock("@/lib/services/notification-service", () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock("@/lib/store/citation-slice", () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));
jest.mock("@/lib/store/workspace-slice", () => ({
  useWorkspaceStore: {
    getState: () => ({ activeWorkspaceId: "default" }),
  },
}));

let useMessageStore: any = null;
let fetchMessages: any = null;

beforeAll(async () => {
  const messageSlice = await import("@/lib/store/message/message-slice");
  const chatSlice = await import("@/lib/store/message/chat-slice");
  useMessageStore = messageSlice.useMessageStore;
  fetchMessages = chatSlice.fetchMessages;
});

describe("fetchMessages preserves optimistic pending messages", () => {
  const chatId = "chat-pending-1";
  const pendingId = "pending-abc-123";

  const get = () => useMessageStore.getState();
  const set = (s: any) =>
    useMessageStore.setState(
      typeof s === "function" ? s(useMessageStore.getState()) : s,
    );

  it("keeps a pending-* optimistic message on the path across a refetch", async () => {
    // Optimistic user message awaiting response_start (send in flight).
    useMessageStore.setState({
      messages: {
        [pendingId]: {
          message_id: pendingId,
          chat_id: chatId,
          parent_id: null,
          kind: "request",
          parts: [{ part_kind: "text", content: "just typed this" }],
          timestamp: "2026-07-04T12:00:00Z",
          status: "sending",
        },
      },
      messagesByChat: { [chatId]: [pendingId] },
      activeMessagePath: { [chatId]: [pendingId] },
      // pendingChatId deliberately NOT set for this chat — simulates a
      // refetch racing the submit after pending state was consumed.
      pendingChatId: null,
      isStreaming: false,
      currentStreamingId: null,
    });

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({ messages: [] }),
      },
    };

    await fetchMessages(mockClient as any, get, set, chatId);

    const state = useMessageStore.getState();
    expect(state.activeMessagePath[chatId]).toContain(pendingId);
    expect(state.messages[pendingId]).toBeDefined();
    expect(state.messages[pendingId].parts[0].content).toBe("just typed this");
  });
});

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
    getState: () => ({ activeWorkspaceId: null }),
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

describe("fetchMessages 404 handling", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useMessageStore.setState({
      messages: {},
      messagesByChat: {},
      activeMessagePath: {},
    });
  });

  it("silently ignores 404 errors", async () => {
    const consoleSpy = jest.spyOn(console, "error").mockImplementation();

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockRejectedValue({ status: 404 }),
      },
    };

    const get = () => useMessageStore.getState();
    const set = (s: any) =>
      useMessageStore.setState(
        typeof s === "function" ? s(useMessageStore.getState()) : s,
      );

    const ok = await fetchMessages(mockClient as any, get, set, "chat-404");

    expect(consoleSpy).not.toHaveBeenCalled();
    // A genuinely missing chat resolves true — retrying (useChatMessages'
    // sole trigger is `false`) can't make it exist; false here = retry storm.
    expect(ok).toBe(true);

    consoleSpy.mockRestore();
  });

  it("purges the missing chat locally and marks it missing", async () => {
    const chat = (id: string) => ({ chat_id: id, title: id });
    useMessageStore.setState({
      chats: [chat("chat-gone"), chat("chat-kept")],
      messages: {
        "m-gone-1": { message_id: "m-gone-1" },
        "m-gone-2": { message_id: "m-gone-2" },
        "m-kept": { message_id: "m-kept" },
      },
      messagesByChat: {
        "chat-gone": ["m-gone-1", "m-gone-2"],
        "chat-kept": ["m-kept"],
      },
      activeMessagePath: {
        "chat-gone": ["m-gone-1", "m-gone-2"],
        "chat-kept": ["m-kept"],
      },
      queuedSubmissions: {
        "chat-gone": { status: "queued", parts: [] },
        "chat-kept": { status: "queued", parts: [] },
      },
      missingChatIds: {},
    } as any);
    const mockClient = {
      entmoot: { getChat: jest.fn().mockRejectedValue({ status: 404 }) },
    };
    const get = () => useMessageStore.getState();
    const set = (s: any) =>
      useMessageStore.setState(
        typeof s === "function" ? s(useMessageStore.getState()) : s,
      );

    const ok = await fetchMessages(mockClient as any, get, set, "chat-gone");

    expect(ok).toBe(true);
    const state = useMessageStore.getState();
    expect(state.chats.map((c: any) => c.chat_id)).toEqual(["chat-kept"]);
    expect(state.messages).toEqual({ "m-kept": { message_id: "m-kept" } });
    expect(state.messagesByChat).toEqual({ "chat-kept": ["m-kept"] });
    expect(state.activeMessagePath).toEqual({ "chat-kept": ["m-kept"] });
    expect(state.queuedSubmissions).toEqual({
      "chat-kept": { status: "queued", parts: [] },
    });
    expect(state.missingChatIds).toEqual({ "chat-gone": true });
  });

  it("silently ignores NotFoundError", async () => {
    const consoleSpy = jest.spyOn(console, "error").mockImplementation();

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockRejectedValue({ name: "NotFoundError" }),
      },
    };

    const get = () => useMessageStore.getState();
    const set = (s: any) =>
      useMessageStore.setState(
        typeof s === "function" ? s(useMessageStore.getState()) : s,
      );

    const ok = await fetchMessages(mockClient as any, get, set, "chat-not-found");

    expect(consoleSpy).not.toHaveBeenCalled();
    expect(ok).toBe(true);

    consoleSpy.mockRestore();
  });

  it("logs non-404 errors", async () => {
    const consoleSpy = jest.spyOn(console, "error").mockImplementation();

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockRejectedValue({ status: 500, message: "Server error" }),
      },
    };

    const get = () => useMessageStore.getState();
    const set = (s: any) =>
      useMessageStore.setState(
        typeof s === "function" ? s(useMessageStore.getState()) : s,
      );

    const ok = await fetchMessages(mockClient as any, get, set, "chat-error");

    expect(consoleSpy).toHaveBeenCalledWith(
      "Failed to fetch messages:",
      expect.objectContaining({ status: 500 }),
    );
    // Transient failure resolves false — this is what arms the retry loop.
    expect(ok).toBe(false);

    consoleSpy.mockRestore();
  });

  it("resolves false when the response has no messages payload", async () => {
    const consoleSpy = jest.spyOn(console, "error").mockImplementation();
    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({ chat_id: "chat-empty" }),
      },
    };
    const get = () => useMessageStore.getState();
    const set = (s: any) =>
      useMessageStore.setState(
        typeof s === "function" ? s(useMessageStore.getState()) : s,
      );

    const ok = await fetchMessages(mockClient as any, get, set, "chat-empty");

    expect(ok).toBe(false);
    consoleSpy.mockRestore();
  });

  it("resolves true when the fetch is skipped for a pending generation", async () => {
    const mockClient = {
      entmoot: { getChat: jest.fn() },
    };
    useMessageStore.setState({ pendingChatId: "chat-pending" } as any);
    const get = () => useMessageStore.getState();
    const set = (s: any) =>
      useMessageStore.setState(
        typeof s === "function" ? s(useMessageStore.getState()) : s,
      );

    const ok = await fetchMessages(mockClient as any, get, set, "chat-pending");

    // Skip is success, not failure — the SSE stream owns this chat's
    // messages; a false here would retry-loop against the skip guard.
    expect(ok).toBe(true);
    expect(mockClient.entmoot.getChat).not.toHaveBeenCalled();
    useMessageStore.setState({ pendingChatId: null } as any);
  });
});

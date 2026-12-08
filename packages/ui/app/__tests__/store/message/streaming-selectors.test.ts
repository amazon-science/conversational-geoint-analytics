import { useMessageStore } from "@/lib/store/message/message-slice";

jest.mock("jose", () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

jest.mock("@/lib/services/notification-service", () => ({
  showResponseCompletedToast: jest.fn(),
}));

jest.mock("@/lib/store/citation-slice", () => ({
  useCitationStore: {
    getState: jest.fn(() => ({
      addCitation: jest.fn(),
      addDocument: jest.fn(),
    })),
  },
}));

function setStreamingState(overrides: Record<string, any>) {
  useMessageStore.setState({
    activeGenerations: new Set<string>(),
    activeGenerationChats: {},
    isStreaming: false,
    currentStreamingId: null,
    messages: {},
    ...overrides,
  });
}

describe("per-chat streaming selectors", () => {
  beforeEach(() => {
    setStreamingState({});
  });

  describe("isChatStreaming (via activeGenerationChats)", () => {
    it("returns false when no streams are active", () => {
      setStreamingState({
        activeGenerations: new Set(),
        activeGenerationChats: {},
      });

      const state = useMessageStore.getState();
      const genChats = state.activeGenerationChats;
      const isStreaming = Object.values(genChats).includes("chat-1");
      expect(isStreaming).toBe(false);
    });

    it("returns true when chat has an active generation", () => {
      setStreamingState({
        activeGenerations: new Set(["resp-1"]),
        activeGenerationChats: { "resp-1": "chat-1" },
      });

      const state = useMessageStore.getState();
      const isStreaming = Object.values(state.activeGenerationChats).includes("chat-1");
      expect(isStreaming).toBe(true);
    });

    it("returns false for a different chat that is not streaming", () => {
      setStreamingState({
        activeGenerations: new Set(["resp-1"]),
        activeGenerationChats: { "resp-1": "chat-1" },
      });

      const state = useMessageStore.getState();
      const isStreaming = Object.values(state.activeGenerationChats).includes("chat-2");
      expect(isStreaming).toBe(false);
    });

    it("correctly tracks multiple concurrent streams for different chats", () => {
      setStreamingState({
        activeGenerations: new Set(["resp-1", "resp-2", "resp-3"]),
        activeGenerationChats: {
          "resp-1": "chat-1",
          "resp-2": "chat-2",
          "resp-3": "chat-1",
        },
      });

      const state = useMessageStore.getState();
      const chat1Streaming = Object.values(state.activeGenerationChats).includes("chat-1");
      const chat2Streaming = Object.values(state.activeGenerationChats).includes("chat-2");
      const chat3Streaming = Object.values(state.activeGenerationChats).includes("chat-3");

      expect(chat1Streaming).toBe(true);
      expect(chat2Streaming).toBe(true);
      expect(chat3Streaming).toBe(false);
    });
  });

  describe("streamingMessageId for chat", () => {
    it("returns the response_id streaming for a given chat", () => {
      setStreamingState({
        activeGenerations: new Set(["resp-aaa"]),
        activeGenerationChats: { "resp-aaa": "chat-1" },
      });

      const state = useMessageStore.getState();
      const streamingId = Object.entries(state.activeGenerationChats)
        .find(([, chatId]) => chatId === "chat-1")?.[0] ?? null;
      expect(streamingId).toBe("resp-aaa");
    });

    it("returns null when chat is not streaming", () => {
      setStreamingState({
        activeGenerations: new Set(["resp-aaa"]),
        activeGenerationChats: { "resp-aaa": "chat-other" },
      });

      const state = useMessageStore.getState();
      const streamingId = Object.entries(state.activeGenerationChats)
        .find(([, chatId]) => chatId === "chat-1")?.[0] ?? null;
      expect(streamingId).toBeNull();
    });

    it("returns first matching response when chat has multiple active generations", () => {
      setStreamingState({
        activeGenerations: new Set(["resp-1", "resp-2"]),
        activeGenerationChats: { "resp-1": "chat-1", "resp-2": "chat-1" },
      });

      const state = useMessageStore.getState();
      const streamingId = Object.entries(state.activeGenerationChats)
        .find(([, chatId]) => chatId === "chat-1")?.[0] ?? null;
      expect(["resp-1", "resp-2"]).toContain(streamingId);
    });
  });

  describe("independence between global isStreaming and per-chat state", () => {
    it("per-chat streaming works even when global isStreaming is false", () => {
      setStreamingState({
        isStreaming: false,
        currentStreamingId: null,
        activeGenerations: new Set(["resp-1"]),
        activeGenerationChats: { "resp-1": "chat-1" },
      });

      const state = useMessageStore.getState();
      expect(state.isStreaming).toBe(false);
      expect(Object.values(state.activeGenerationChats).includes("chat-1")).toBe(true);
    });

    it("global isStreaming being true does not affect unrelated chats", () => {
      setStreamingState({
        isStreaming: true,
        currentStreamingId: "resp-1",
        activeGenerations: new Set(["resp-1"]),
        activeGenerationChats: { "resp-1": "chat-1" },
      });

      const state = useMessageStore.getState();
      expect(Object.values(state.activeGenerationChats).includes("chat-2")).toBe(false);
    });
  });
});

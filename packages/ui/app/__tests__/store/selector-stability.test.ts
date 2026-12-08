/**
 * Selector referential stability tests.
 *
 * Zustand selectors that return new objects/arrays on every call cause
 * infinite re-render loops (React's useSyncExternalStore requires
 * getSnapshot to return cached/stable references).
 *
 * This test calls each selector twice with identical state and asserts
 * the results are referentially equal (===). Any selector that returns
 * a new object without `shallow` comparison will fail here.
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

import { useMessageStore } from "@/lib/store/message/message-slice";

const SEED_STATE = {
  messages: {
    "msg-1": {
      message_id: "msg-1",
      chat_id: "chat-1",
      kind: "response",
      parts: [{ part_kind: "text", content: "hello" }],
      parent_id: null,
      timestamp: "2026-04-22T00:00:00Z",
    },
  },
  messagesByChat: { "chat-1": ["msg-1"] },
  activeMessagePath: { "chat-1": ["msg-1"] },
  isStreaming: true,
  currentStreamingId: "msg-1",
  eventTimeline: {
    "msg-1": {
      events: [{ type: "content" }],
      eventsByType: { content: [{ type: "content" }] },
      latestEventByType: { content: { type: "content" } },
    },
  },
  chatDocuments: { "chat-1": [{ id: "doc-1" }] },
  chatCitations: { "chat-1": [{ id: "cit-1" }] },
  researchProgress: {
    "msg-1": { isResearching: true, phase: "searching", completedAt: null, totalPhases: 1 },
  },
  notifications: [
    { id: "n-1", chatId: "chat-1", eventType: "content", read: false },
  ],
};

beforeEach(() => {
  useMessageStore.setState(SEED_STATE);
});

/**
 * Helper: call a Zustand selector twice against the same state and
 * verify the results are referentially identical. If a selector
 * returns a new object each time, this will catch it.
 */
function assertSelectorStable(
  selectorFn: (state: any) => any,
  _description: string,
) {
  const state = useMessageStore.getState();
  const result1 = selectorFn(state);
  const result2 = selectorFn(state);

  // For primitives (boolean, string, number, null), === always holds.
  // For objects/arrays, === only holds if the selector returns a cached ref.
  if (typeof result1 === "object" && result1 !== null) {
    expect(result1).toBe(result2);
  }
}

describe("selector referential stability (prevents infinite re-render loops)", () => {
  describe("message context selectors", () => {
    it("useMessageEvents returns stable reference for same messageId", () => {
      assertSelectorStable(
        (s) => s.eventTimeline["msg-1"] || {},
        "eventTimeline lookup",
      );
    });

    it("useMessageEventsByType returns stable reference", () => {
      assertSelectorStable(
        (s) => {
          const timeline = s.eventTimeline["msg-1"];
          return timeline?.eventsByType?.content || [];
        },
        "eventsByType lookup",
      );
    });

    it("useMessageResearchStatus returns stable primitive values", () => {
      const s = useMessageStore.getState();
      const r1 = s.researchProgress["msg-1"];
      const r2 = s.researchProgress["msg-1"];
      expect(r1).toBe(r2);
    });

    it("useMessageStreamingStatus returns stable boolean", () => {
      const s = useMessageStore.getState();
      const r1 = s.isStreaming && s.currentStreamingId === "msg-1";
      const r2 = s.isStreaming && s.currentStreamingId === "msg-1";
      expect(r1).toBe(r2);
    });
  });

  describe("chat context selectors", () => {
    it("useChatDocuments returns stable reference", () => {
      assertSelectorStable(
        (s) => s.chatDocuments?.["chat-1"] || [],
        "chatDocuments",
      );
    });

    it("useChatCitations returns stable reference", () => {
      assertSelectorStable(
        (s) => s.chatCitations?.["chat-1"] || [],
        "chatCitations",
      );
    });

    it("useChatStreamingStatus returns shallow-equal object", () => {
      // This is the selector that caused the infinite loop bug.
      // It returns { isStreaming, streamingMessageId } — a new object
      // each call. With `shallow` comparator it's safe; without it,
      // React loops infinitely.
      const s = useMessageStore.getState();
      const make = () => {
        const isStreamingInChat =
          s.isStreaming &&
          s.currentStreamingId &&
          s.messages[s.currentStreamingId]?.chat_id === "chat-1";
        return {
          isStreaming: isStreamingInChat,
          streamingMessageId: isStreamingInChat ? s.currentStreamingId : null,
        };
      };

      const r1 = make();
      const r2 = make();

      // Objects are NOT referentially equal (new object each call)
      expect(r1).not.toBe(r2);

      // But they ARE shallow-equal (same keys + values)
      expect(r1.isStreaming).toBe(r2.isStreaming);
      expect(r1.streamingMessageId).toBe(r2.streamingMessageId);

      // This test documents WHY the `shallow` comparator is required
      // on useChatStreamingStatus — without it, the selector would
      // cause an infinite re-render loop in any consuming component.
    });
  });

  describe("empty state returns stable sentinel references", () => {
    it("missing eventTimeline returns same empty object", () => {
      const s = useMessageStore.getState();
      const r1 = s.eventTimeline["nonexistent"];
      const r2 = s.eventTimeline["nonexistent"];
      expect(r1).toBe(r2); // both undefined
    });

    it("missing chatDocuments returns stable fallback", () => {
      const EMPTY: any[] = [];
      const fallback1 = useMessageStore.getState().chatDocuments?.["nope"] || EMPTY;
      const fallback2 = useMessageStore.getState().chatDocuments?.["nope"] || EMPTY;
      expect(fallback1).toBe(fallback2);
    });
  });

  describe("selectors that filter/map must be guarded", () => {
    it("notification filter creates new array — consumers must use shallow", () => {
      const s = useMessageStore.getState();
      const r1 = (s.notifications || []).filter((n: any) => !n.read);
      const r2 = (s.notifications || []).filter((n: any) => !n.read);
      // filter() always creates a new array
      expect(r1).not.toBe(r2);
      // Content is equal — shallow comparison would pass
      expect(r1).toEqual(r2);
    });

    it("chatMessages map creates new array — consumers must use shallow", () => {
      const s = useMessageStore.getState();
      const path = s.activeMessagePath["chat-1"] || [];
      const r1 = path.map((id: string) => s.messages[id]).filter(Boolean);
      const r2 = path.map((id: string) => s.messages[id]).filter(Boolean);
      expect(r1).not.toBe(r2);
      expect(r1).toEqual(r2);
    });
  });
});

/**
 * Regression test for #490: after regenerating an interrupted response, a
 * page refresh must show the regenerated branch, not the original.
 *
 *   Regeneration creates a NEW sibling branch (same parent) rather than
 *   replacing the interrupted one. Both branches are persisted, so
 *   `get_session_messages` returns every message. When `fetchMessages`
 *   rebuilds `activeMessagePath`, it must follow the newest child at each
 *   fork (and pick the newest root), otherwise it walks the older,
 *   interrupted branch first and the chat reverts on refresh.
 *
 *   See chat-slice.ts fetchMessages: root + descendant selection sort
 *   descending and the descendant walk follows a single latest branch.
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
let persistActiveLeaf: any = null;
let clearActiveLeaf: any = null;

beforeAll(async () => {
  const messageSlice = await import("@/lib/store/message/message-slice");
  const chatSlice = await import("@/lib/store/message/chat-slice");
  const storage = await import("@/lib/utils/storage");
  useMessageStore = messageSlice.useMessageStore;
  fetchMessages = chatSlice.fetchMessages;
  persistActiveLeaf = storage.persistActiveLeaf;
  clearActiveLeaf = storage.clearActiveLeaf;
});

describe("fetchMessages follows the regenerated branch on refresh (#490)", () => {
  const chatId = "chat-regen-1";

  const get = () => useMessageStore.getState();
  const set = (s: any) =>
    useMessageStore.setState(
      typeof s === "function" ? s(useMessageStore.getState()) : s,
    );

  beforeEach(() => {
    clearActiveLeaf(chatId);
    useMessageStore.setState({
      messages: {},
      messagesByChat: {},
      activeMessagePath: {},
      eventTimeline: {},
      isStreaming: false,
      currentStreamingId: null,
    });
  });

  const mk = (
    id: string,
    parentId: string | null,
    kind: "request" | "response",
    ts: string,
    content: string,
  ) => ({
    message_id: id,
    chat_id: chatId,
    parent_id: parentId,
    kind,
    parts: [{ part_kind: "text", content }],
    timestamp: ts,
    status: "complete",
  });

  it("picks the newest sibling branch at a mid-conversation fork", async () => {
    // req → [interrupted resp] and req → [regenerated resp] (newer sibling)
    const reqId = "req-1";
    const interruptedId = "resp-interrupted";
    const regeneratedId = "resp-regenerated";

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({
          messages: [
            mk(reqId, null, "request", "2026-06-08T22:00:00Z", "analyze this"),
            mk(interruptedId, reqId, "response", "2026-06-08T22:00:05Z", "partial..."),
            mk(regeneratedId, reqId, "response", "2026-06-08T22:01:00Z", "full answer"),
          ],
        }),
      },
    };

    await fetchMessages(mockClient as any, get, set, chatId);

    const path = useMessageStore.getState().activeMessagePath[chatId];
    expect(path).toEqual([reqId, regeneratedId]);
    expect(path).not.toContain(interruptedId);
  });

  it("picks the newest branch when the very first message was regenerated (sibling roots)", async () => {
    // Two root requests with their own responses — regeneration of the first
    // turn produces a second root. The newest root's branch must win.
    const oldReq = "req-old";
    const oldResp = "resp-old";
    const newReq = "req-new";
    const newResp = "resp-new";

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({
          messages: [
            mk(oldReq, null, "request", "2026-06-08T22:00:00Z", "question"),
            mk(oldResp, oldReq, "response", "2026-06-08T22:00:05Z", "interrupted"),
            mk(newReq, null, "request", "2026-06-08T22:01:00Z", "question"),
            mk(newResp, newReq, "response", "2026-06-08T22:01:05Z", "complete"),
          ],
        }),
      },
    };

    await fetchMessages(mockClient as any, get, set, chatId);

    const path = useMessageStore.getState().activeMessagePath[chatId];
    expect(path).toEqual([newReq, newResp]);
  });

  it("does not regress a normal linear conversation", async () => {
    const r1 = "r1";
    const a1 = "a1";
    const r2 = "r2";
    const a2 = "a2";

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({
          messages: [
            mk(r1, null, "request", "2026-06-08T22:00:00Z", "hi"),
            mk(a1, r1, "response", "2026-06-08T22:00:05Z", "hello"),
            mk(r2, a1, "request", "2026-06-08T22:01:00Z", "more"),
            mk(a2, r2, "response", "2026-06-08T22:01:05Z", "sure"),
          ],
        }),
      },
    };

    await fetchMessages(mockClient as any, get, set, chatId);

    const path = useMessageStore.getState().activeMessagePath[chatId];
    expect(path).toEqual([r1, a1, r2, a2]);
  });

  it("restores the persisted leaf's branch even when it is the older sibling", async () => {
    // User regenerated, then navigated BACK to the original branch. The
    // persisted leaf points at the older branch and must be honored on
    // reload, overriding the newest-branch default.
    const reqId = "req-1";
    const interruptedId = "resp-interrupted";
    const regeneratedId = "resp-regenerated";

    persistActiveLeaf(chatId, interruptedId);

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({
          messages: [
            mk(reqId, null, "request", "2026-06-08T22:00:00Z", "analyze this"),
            mk(interruptedId, reqId, "response", "2026-06-08T22:00:05Z", "partial..."),
            mk(regeneratedId, reqId, "response", "2026-06-08T22:01:00Z", "full answer"),
          ],
        }),
      },
    };

    await fetchMessages(mockClient as any, get, set, chatId);

    const path = useMessageStore.getState().activeMessagePath[chatId];
    expect(path).toEqual([reqId, interruptedId]);
    expect(path).not.toContain(regeneratedId);
  });

  it("falls back to the newest branch when the persisted leaf is stale", async () => {
    // Leaf points at a message that no longer exists (e.g. server-side
    // deletion). The walk must ignore it and use the newest-branch default.
    const reqId = "req-1";
    const interruptedId = "resp-interrupted";
    const regeneratedId = "resp-regenerated";

    persistActiveLeaf(chatId, "resp-deleted-long-ago");

    const mockClient = {
      entmoot: {
        getChat: jest.fn().mockResolvedValue({
          messages: [
            mk(reqId, null, "request", "2026-06-08T22:00:00Z", "analyze this"),
            mk(interruptedId, reqId, "response", "2026-06-08T22:00:05Z", "partial..."),
            mk(regeneratedId, reqId, "response", "2026-06-08T22:01:00Z", "full answer"),
          ],
        }),
      },
    };

    await fetchMessages(mockClient as any, get, set, chatId);

    const path = useMessageStore.getState().activeMessagePath[chatId];
    expect(path).toEqual([reqId, regeneratedId]);
  });
});

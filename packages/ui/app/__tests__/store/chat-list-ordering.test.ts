/**
 * Verifies the chat-list ordering fix on the standard chat path:
 *
 *   When a user sends a message in chat A, that chat must move to the
 *   top of the sidebar without waiting for a refetch. The store mirrors
 *   the backend's `sessions.updated_at = NOW()` bump locally so the
 *   sidebar (sorted by `updated_at DESC`) reflects the new order
 *   immediately.
 *
 *   See message-core.ts: optimistic `updated_at` bump in
 *   `startMessageGeneration`. Backend counterpart: PostgresSessionStore
 *   `create_message` runs INSERT + UPDATE inside one transaction.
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
// Standard chat (LangChain) agent — exercises the SSE branch the
// vast majority of users hit.
jest.mock("@/lib/store/settings-slice", () => ({
  useSettingsStore: { getState: () => ({ selectedAgentId: "chat" }) },
}));
jest.mock("@fangorn/core", () => ({
  generateUUID: jest.requireActual("@fangorn/core").generateUUID,
}));

let useMessageStore: any = null;

const makeMockClient = () => ({
  entmoot: {
    submitExecution: jest.fn().mockResolvedValue({ execution_id: "exec-1" }),
    // Minimal terminal stream — the optimistic updated_at bump runs *before*
    // the stream begins, but the stream must still end with response_end:
    // a stream that ends without a terminal event is treated as a dropped
    // connection and triggers the reconnect loop.
    streamExecutionEvents: jest.fn().mockImplementation(async function* () {
      yield {
        event: "response_end",
        data: {
          type: "response_end",
          response_id: "exec-1",
          sequence: 1,
          status: "complete",
          metadata: {},
        },
      };
    }),
  },
});

beforeAll(async () => {
  const mod = await import("@/lib/store/message/message-slice");
  useMessageStore = mod.useMessageStore;
});

const seed = () => ({
  chats: [
    { chat_id: "chat-A", title: "Older", updated_at: "2026-01-01T00:00:00Z" } as any,
    { chat_id: "chat-B", title: "Newer", updated_at: "2026-06-01T00:00:00Z" } as any,
  ],
});

describe("chat-list ordering — optimistic updated_at bump", () => {
  it("sending a message in the older chat moves it to the front of the sorted list", async () => {
    useMessageStore.setState(seed());

    await useMessageStore
      .getState()
      .startMessageGeneration(makeMockClient() as any, "chat-A", "hello", null);

    const { chats } = useMessageStore.getState();
    const chatA = chats.find((c: any) => c.chat_id === "chat-A");
    const chatB = chats.find((c: any) => c.chat_id === "chat-B");

    // chat-A's optimistic timestamp must now be more recent than chat-B's seed.
    expect(new Date(chatA.updated_at).getTime()).toBeGreaterThan(
      new Date(chatB.updated_at).getTime(),
    );

    // Apply the same sort the sidebar uses — chat-A floats to the front.
    const sorted = [...chats].sort(
      (a: any, b: any) =>
        new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime(),
    );
    expect(sorted[0].chat_id).toBe("chat-A");
  });

  it("does not bump unrelated chats", async () => {
    useMessageStore.setState(seed());
    const seedB = useMessageStore
      .getState()
      .chats.find((c: any) => c.chat_id === "chat-B").updated_at;

    await useMessageStore
      .getState()
      .startMessageGeneration(makeMockClient() as any, "chat-A", "hello", null);

    const chatB = useMessageStore
      .getState()
      .chats.find((c: any) => c.chat_id === "chat-B");
    expect(chatB.updated_at).toBe(seedB);
  });

  it("bump runs before submission so a network failure still reorders the sidebar", async () => {
    useMessageStore.setState(seed());

    const failingClient = {
      entmoot: {
        submitExecution: jest
          .fn()
          .mockRejectedValue(new Error("network down")),
      },
    };

    await useMessageStore
      .getState()
      .startMessageGeneration(failingClient as any, "chat-A", "hello", null);

    // Even though submission failed, the user still sent — the chat
    // should reflect that locally so retry/queue behavior makes sense.
    const chatA = useMessageStore
      .getState()
      .chats.find((c: any) => c.chat_id === "chat-A");
    expect(new Date(chatA.updated_at).getTime()).toBeGreaterThan(
      new Date("2026-06-01T00:00:00Z").getTime(),
    );
  });
});

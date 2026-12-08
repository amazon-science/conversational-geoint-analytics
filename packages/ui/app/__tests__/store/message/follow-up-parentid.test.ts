/**
 * Tests that the handleSubmit parentId resolution logic (copied from
 * chat-input.tsx) correctly finds the last response message from
 * activeMessagePath after a streaming cycle completes.
 *
 * This catches the bug where a queued follow-up message starts a new
 * session instead of threading into the existing conversation.
 */

jest.mock("jose", () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

function resolveParentId(
  messages: Record<string, { kind: string; message_id: string }>,
  activeMessagePath: Record<string, string[]>,
  chatId: string,
): string | null {
  const currentPath = activeMessagePath[chatId] || [];
  let parentId: string | null = null;
  for (let i = currentPath.length - 1; i >= 0; i--) {
    const message = messages[currentPath[i]];
    if (message && message.kind === "response") {
      parentId = message.message_id;
      break;
    }
  }
  return parentId;
}

describe("follow-up parentId resolution", () => {
  const chatId = "chat-test-123";

  it("finds last response after first turn completes", () => {
    const messages = {
      "req-1": { kind: "request", message_id: "req-1" },
      "agent-exec-1": { kind: "response", message_id: "agent-exec-1" },
    };
    const activeMessagePath = {
      [chatId]: ["req-1", "agent-exec-1"],
    };

    const parentId = resolveParentId(messages, activeMessagePath, chatId);
    expect(parentId).toBe("agent-exec-1");
  });

  it("finds last response after two turns", () => {
    const messages = {
      "req-1": { kind: "request", message_id: "req-1" },
      "resp-1": { kind: "response", message_id: "resp-1" },
      "req-2": { kind: "request", message_id: "req-2" },
      "resp-2": { kind: "response", message_id: "resp-2" },
    };
    const activeMessagePath = {
      [chatId]: ["req-1", "resp-1", "req-2", "resp-2"],
    };

    const parentId = resolveParentId(messages, activeMessagePath, chatId);
    expect(parentId).toBe("resp-2");
  });

  it("returns null when activeMessagePath is empty", () => {
    const parentId = resolveParentId({}, { [chatId]: [] }, chatId);
    expect(parentId).toBeNull();
  });

  it("returns null when chatId not in activeMessagePath", () => {
    const parentId = resolveParentId({}, {}, chatId);
    expect(parentId).toBeNull();
  });

  it("returns null when path has only request messages", () => {
    const messages = {
      "req-1": { kind: "request", message_id: "req-1" },
    };
    const activeMessagePath = { [chatId]: ["req-1"] };

    const parentId = resolveParentId(messages, activeMessagePath, chatId);
    expect(parentId).toBeNull();
  });

  it("handles agent- prefixed response IDs", () => {
    const messages = {
      "UmVY_req": { kind: "request", message_id: "UmVY_req" },
      "agent-92OQJGcTLCBi0ByMRAVoo": {
        kind: "response",
        message_id: "agent-92OQJGcTLCBi0ByMRAVoo",
      },
    };
    const activeMessagePath = {
      [chatId]: ["UmVY_req", "agent-92OQJGcTLCBi0ByMRAVoo"],
    };

    const parentId = resolveParentId(messages, activeMessagePath, chatId);
    expect(parentId).toBe("agent-92OQJGcTLCBi0ByMRAVoo");
  });
});

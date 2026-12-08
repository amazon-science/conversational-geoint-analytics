/**
 * Tests that follow-up messages (queued or sequential) thread into the
 * conversation tree rather than starting new sessions.
 *
 * The client no longer assembles the transcript — the server rebuilds history
 * from its own store, walking the branch selected by ``parent_message_id``
 * (#704). So the client's only threading responsibility is choosing the correct
 * parent: the last RESPONSE in the active path. That branch-anchor resolution
 * is what these tests cover (it feeds ``parent_message_id`` on submit, mirroring
 * chat-input.tsx's handleSubmit).
 */

jest.mock("jose", () => ({
  EncryptJWT: jest.fn(),
  jwtDecrypt: jest.fn(),
}));

interface StubMessage {
  message_id: string;
  parent_id: string | null;
  chat_id: string;
  kind: "request" | "response";
}

function makeMessage(overrides: {
  message_id: string;
  parentId?: string | null;
  chat_id: string;
  kind: "request" | "response";
}): StubMessage {
  return {
    message_id: overrides.message_id,
    parent_id: overrides.parentId ?? null,
    chat_id: overrides.chat_id,
    kind: overrides.kind,
  };
}

/** The parent-selection handleSubmit performs: last response in the path. This
 * id is sent as ``parent_message_id``; the server anchors the branch on it. */
function resolveParentId(
  messages: Record<string, StubMessage>,
  path: string[],
): string | null {
  for (let i = path.length - 1; i >= 0; i--) {
    const message = messages[path[i]];
    if (message && message.kind === "response") {
      return message.message_id;
    }
  }
  return null;
}

describe("branch-anchor (parent_message_id) resolution", () => {
  const chatId = "chat-abc123";

  it("follow-up after first turn anchors on the last response", () => {
    const messages = {
      "user-1": makeMessage({
        message_id: "user-1",
        parentId: null,
        chat_id: chatId,
        kind: "request",
      }),
      "agent-exec-1": makeMessage({
        message_id: "agent-exec-1",
        parentId: "user-1",
        chat_id: chatId,
        kind: "response",
      }),
    };
    const path = ["user-1", "agent-exec-1"];

    // The server rebuilds the transcript from this anchor; the client sends
    // only the new user message plus this parent_message_id.
    expect(resolveParentId(messages, path)).toBe("agent-exec-1");
  });

  it("resolves the last response even in a multi-turn path", () => {
    const messages = {
      u1: makeMessage({ message_id: "u1", parentId: null, chat_id: chatId, kind: "request" }),
      r1: makeMessage({ message_id: "r1", parentId: "u1", chat_id: chatId, kind: "response" }),
      u2: makeMessage({ message_id: "u2", parentId: "r1", chat_id: chatId, kind: "request" }),
      r2: makeMessage({ message_id: "r2", parentId: "u2", chat_id: chatId, kind: "response" }),
    };
    const path = ["u1", "r1", "u2", "r2"];

    expect(resolveParentId(messages, path)).toBe("r2");
  });

  it("empty active path yields a null parent (a fresh root turn)", () => {
    const messages = {
      u1: makeMessage({ message_id: "u1", parentId: null, chat_id: chatId, kind: "request" }),
    };
    expect(resolveParentId(messages, [])).toBeNull();
  });

  it("a path with no response yet yields a null parent", () => {
    const messages = {
      u1: makeMessage({ message_id: "u1", parentId: null, chat_id: chatId, kind: "request" }),
    };
    // Only the optimistic user turn is on the path; no response to anchor on.
    expect(resolveParentId(messages, ["u1"])).toBeNull();
  });
});

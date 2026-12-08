/**
 * interruptChat / interruptStream — #615 contract.
 *
 * Stop requests cancellation of the REAL execution and keeps the SSE stream
 * open: response_end(status="cancelled") from the server is the single
 * authoritative terminal. Consequences pinned here:
 *  - With a real execution id: cancelExecution(id) is called, the control
 *    flips to "cancelling", the AbortController is NOT aborted, the control
 *    is NOT cleared, and no generation is optimistically completed.
 *  - During submission (executionId null): only cancelRequested is set; the
 *    cancel endpoint is never called with an empty id.
 *  - Cancel API failure: destructive toast, control retained in "streaming"
 *    so Stop can be retried.
 *  - interruptStream applies the same semantics to every active stream.
 */

import { MessageState } from "@/lib/store/message/message-types";
import { interruptChat, interruptStream } from "@/lib/store/message/message-handlers";
import {
  setStreamControl,
  getStreamControl,
  getAllActiveStreams,
  clearStreamState,
} from "@/lib/store/message/sse-abort";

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

const mockToast = jest.fn();
jest.mock("@/components/ui/use-toast", () => ({
  toast: (...args: unknown[]) => mockToast(...args),
}));

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("interruptChat (#615)", () => {
  let mockState: Partial<MessageState>;
  const getMock = jest.fn(() => mockState as MessageState);
  const setMock = jest.fn((updater) => {
    if (typeof updater === "function") {
      const partial = updater(mockState);
      mockState = { ...mockState, ...partial };
    } else {
      mockState = { ...mockState, ...updater };
    }
  });

  beforeEach(() => {
    clearStreamState();
    mockToast.mockClear();
    mockState = {
      messages: {},
      activeGenerations: new Set(["resp-1", "resp-2", "resp-3"]),
      activeGenerationChats: {
        "resp-1": "chat-A",
        "resp-2": "chat-B",
        "resp-3": "chat-A",
      },
      updateMessageStatus: jest.fn(),
    };
    getMock.mockReturnValue(mockState as MessageState);
  });

  it("cancels the real execution and keeps the stream open", () => {
    const controller = new AbortController();
    const cancelMock = jest.fn().mockResolvedValue(undefined);
    const client = { entmoot: { cancelExecution: cancelMock } } as any;

    setStreamControl("chat-A", {
      abortController: controller,
      executionId: "exec-1",
      client,
    });

    interruptChat("chat-A", getMock, setMock);

    expect(cancelMock).toHaveBeenCalledWith("exec-1");
    // The stream is NOT torn down — the terminal event owns cleanup.
    expect(controller.signal.aborted).toBe(false);
    expect(getStreamControl("chat-A")).toMatchObject({
      phase: "cancelling",
      executionId: "exec-1",
    });
  });

  it("does not optimistically complete generations or clear tracking", () => {
    setStreamControl("chat-A", {
      abortController: new AbortController(),
      executionId: "exec-1",
      client: { entmoot: { cancelExecution: jest.fn().mockResolvedValue(undefined) } } as any,
    });

    interruptChat("chat-A", getMock, setMock);

    const gens = mockState.activeGenerations as Set<string>;
    expect(gens.has("resp-1")).toBe(true);
    expect(gens.has("resp-3")).toBe(true);
    expect(mockState.updateMessageStatus).not.toHaveBeenCalled();
  });

  it("during submission sets cancelRequested and never calls cancel with an empty id", () => {
    const controller = new AbortController();
    const cancelMock = jest.fn().mockResolvedValue(undefined);
    setStreamControl("chat-A", {
      abortController: controller,
      executionId: null,
      phase: "submitting",
      client: { entmoot: { cancelExecution: cancelMock } } as any,
    });

    interruptChat("chat-A", getMock, setMock);

    expect(cancelMock).not.toHaveBeenCalled();
    expect(controller.signal.aborted).toBe(false);
    expect(getStreamControl("chat-A")).toMatchObject({
      phase: "submitting",
      cancelRequested: true,
      executionId: null,
    });
    // No local state was optimistically finalized.
    expect(mockState.updateMessageStatus).not.toHaveBeenCalled();
    expect((mockState.activeGenerations as Set<string>).size).toBe(3);
  });

  it("surfaces a cancel API failure with a destructive toast and allows retry", async () => {
    const cancelMock = jest.fn().mockRejectedValue(new Error("boom"));
    setStreamControl("chat-A", {
      abortController: new AbortController(),
      executionId: "exec-1",
      client: { entmoot: { cancelExecution: cancelMock } } as any,
    });

    const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
    try {
      interruptChat("chat-A", getMock, setMock);
      await flush();

      expect(mockToast).toHaveBeenCalledWith(
        expect.objectContaining({ variant: "destructive" }),
      );
      // Control retained and back in a retryable phase.
      expect(getStreamControl("chat-A")).toMatchObject({
        phase: "streaming",
        executionId: "exec-1",
      });

      interruptChat("chat-A", getMock, setMock);
      expect(cancelMock).toHaveBeenCalledTimes(2);
    } finally {
      errorSpy.mockRestore();
    }
  });

  it("is safe to call for a chat with no stream control", () => {
    interruptChat("chat-C", getMock, setMock);
    const gens = mockState.activeGenerations as Set<string>;
    expect(gens.size).toBe(3);
  });

  it("does not affect other chats' stream controls", () => {
    setStreamControl("chat-A", {
      abortController: new AbortController(),
      executionId: "exec-A",
      client: { entmoot: { cancelExecution: jest.fn().mockResolvedValue(undefined) } } as any,
    });
    setStreamControl("chat-B", {
      abortController: new AbortController(),
      executionId: "exec-B",
      client: { entmoot: { cancelExecution: jest.fn().mockResolvedValue(undefined) } } as any,
    });

    interruptChat("chat-A", getMock, setMock);

    expect(getStreamControl("chat-B")).toMatchObject({
      executionId: "exec-B",
      phase: "streaming",
    });
  });
});

describe("interruptStream (legacy - requests cancel for all)", () => {
  let mockState: Partial<MessageState>;
  const getMock = jest.fn(() => mockState as MessageState);
  const setMock = jest.fn((updater) => {
    if (typeof updater === "function") {
      const partial = updater(mockState);
      mockState = { ...mockState, ...partial };
    } else {
      mockState = { ...mockState, ...updater };
    }
  });

  beforeEach(() => {
    clearStreamState();
    mockToast.mockClear();
    mockState = {
      isStreaming: true,
      currentStreamingId: "resp-1",
      activeGenerations: new Set(["resp-1", "resp-2"]),
      activeGenerationChats: { "resp-1": "chat-1", "resp-2": "chat-2" },
      pendingChatId: "chat-1",
      pendingContent: "hello",
      pendingParentId: null,
      updateMessageStatus: jest.fn(),
      messages: {},
    };
    getMock.mockReturnValue(mockState as MessageState);
  });

  it("requests cancellation for all active streams without aborting them", () => {
    const c1 = new AbortController();
    const c2 = new AbortController();
    const cancel1 = jest.fn().mockResolvedValue(undefined);
    const cancel2 = jest.fn().mockResolvedValue(undefined);

    setStreamControl("chat-1", {
      abortController: c1,
      executionId: "e1",
      client: { entmoot: { cancelExecution: cancel1 } } as any,
    });
    setStreamControl("chat-2", {
      abortController: c2,
      executionId: "e2",
      client: { entmoot: { cancelExecution: cancel2 } } as any,
    });

    interruptStream(getMock, setMock);

    expect(cancel1).toHaveBeenCalledWith("e1");
    expect(cancel2).toHaveBeenCalledWith("e2");
    // Streams stay open — response_end(status="cancelled") is authoritative.
    expect(c1.signal.aborted).toBe(false);
    expect(c2.signal.aborted).toBe(false);
    expect(getAllActiveStreams().size).toBe(2);
    expect(getStreamControl("chat-1")).toMatchObject({ phase: "cancelling" });
    expect(getStreamControl("chat-2")).toMatchObject({ phase: "cancelling" });
  });

  it("flags mid-submission streams instead of cancelling an empty id", () => {
    const cancelMock = jest.fn().mockResolvedValue(undefined);
    setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: null,
      phase: "submitting",
      client: { entmoot: { cancelExecution: cancelMock } } as any,
    });

    interruptStream(getMock, setMock);

    expect(cancelMock).not.toHaveBeenCalled();
    expect(getStreamControl("chat-1")).toMatchObject({
      cancelRequested: true,
      phase: "submitting",
    });
  });
});

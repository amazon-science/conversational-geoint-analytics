import {
  getStreamControl,
  setStreamControl,
  updateStreamControl,
  clearStreamControl,
  getAllActiveStreams,
  clearStreamState,
  getCurrentExecutionId,
  getCurrentClient,
} from "@/lib/store/message/sse-abort";

const mockClient = {
  entmoot: { cancelExecution: jest.fn() },
} as any;

beforeEach(() => {
  clearStreamState();
});

describe("per-chat stream control", () => {
  it("stores and retrieves stream control by chatId", () => {
    const controller = new AbortController();
    setStreamControl("chat-1", {
      abortController: controller,
      executionId: "exec-aaa",
      client: mockClient,
    });

    const control = getStreamControl("chat-1");
    expect(control).not.toBeNull();
    expect(control!.abortController).toBe(controller);
    expect(control!.executionId).toBe("exec-aaa");
    expect(control!.client).toBe(mockClient);
  });

  it("returns null for unknown chatId", () => {
    expect(getStreamControl("unknown")).toBeNull();
  });

  it("supports multiple concurrent streams", () => {
    const c1 = new AbortController();
    const c2 = new AbortController();
    const c3 = new AbortController();

    setStreamControl("chat-1", { abortController: c1, executionId: "e1", client: mockClient });
    setStreamControl("chat-2", { abortController: c2, executionId: "e2", client: mockClient });
    setStreamControl("chat-3", { abortController: c3, executionId: "e3", client: mockClient });

    expect(getStreamControl("chat-1")!.executionId).toBe("e1");
    expect(getStreamControl("chat-2")!.executionId).toBe("e2");
    expect(getStreamControl("chat-3")!.executionId).toBe("e3");
    expect(getAllActiveStreams().size).toBe(3);
  });

  it("clearStreamControl removes only the specified chat", () => {
    setStreamControl("chat-1", { abortController: new AbortController(), executionId: "e1", client: mockClient });
    setStreamControl("chat-2", { abortController: new AbortController(), executionId: "e2", client: mockClient });

    clearStreamControl("chat-1");

    expect(getStreamControl("chat-1")).toBeNull();
    expect(getStreamControl("chat-2")).not.toBeNull();
    expect(getAllActiveStreams().size).toBe(1);
  });

  it("clearStreamState removes all streams", () => {
    setStreamControl("chat-1", { abortController: new AbortController(), executionId: "e1", client: mockClient });
    setStreamControl("chat-2", { abortController: new AbortController(), executionId: "e2", client: mockClient });

    clearStreamState();

    expect(getAllActiveStreams().size).toBe(0);
    expect(getStreamControl("chat-1")).toBeNull();
    expect(getStreamControl("chat-2")).toBeNull();
  });

  it("overwriting a chatId replaces the previous control", () => {
    const c1 = new AbortController();
    const c2 = new AbortController();

    setStreamControl("chat-1", { abortController: c1, executionId: "old", client: mockClient });
    setStreamControl("chat-1", { abortController: c2, executionId: "new", client: mockClient });

    const control = getStreamControl("chat-1");
    expect(control!.abortController).toBe(c2);
    expect(control!.executionId).toBe("new");
    expect(getAllActiveStreams().size).toBe(1);
  });
});

describe("legacy compat functions", () => {
  it("getCurrentExecutionId returns first active stream's execution id", () => {
    expect(getCurrentExecutionId()).toBeNull();

    setStreamControl("chat-1", { abortController: new AbortController(), executionId: "exec-123", client: mockClient });

    expect(getCurrentExecutionId()).toBe("exec-123");
  });

  it("getCurrentClient returns first active stream's client", () => {
    expect(getCurrentClient()).toBeNull();

    setStreamControl("chat-1", { abortController: new AbortController(), executionId: "e1", client: mockClient });

    expect(getCurrentClient()).toBe(mockClient);
  });
});

describe("#615 stream-control contract", () => {
  it("setStreamControl defaults phase to streaming and cancelRequested to false", () => {
    setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: "e1",
      client: mockClient,
    });
    expect(getStreamControl("chat-1")).toMatchObject({
      phase: "streaming",
      cancelRequested: false,
    });
  });

  it("supports a null executionId during submission", () => {
    setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: null,
      phase: "submitting",
      client: mockClient,
    });
    expect(getStreamControl("chat-1")).toMatchObject({
      executionId: null,
      phase: "submitting",
    });
  });

  it("updateStreamControl mutates the existing control object in place", () => {
    setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: null,
      phase: "submitting",
      client: mockClient,
    });
    // Capture the reference like a Stop click during submission would.
    const captured = getStreamControl("chat-1")!;
    captured.cancelRequested = true;

    const updated = updateStreamControl("chat-1", {
      executionId: "exec-real",
      phase: "streaming",
    });

    // Same identity: the captured reference sees the update and vice versa.
    expect(updated).toBe(captured);
    expect(captured.executionId).toBe("exec-real");
    expect(getStreamControl("chat-1")!.cancelRequested).toBe(true);
  });

  it("updateStreamControl returns null when no control is registered", () => {
    expect(updateStreamControl("nope", { phase: "terminal" })).toBeNull();
  });

  it("compare-and-clear removes only when the controller matches", () => {
    const oldController = new AbortController();
    const newController = new AbortController();
    setStreamControl("chat-1", {
      abortController: newController,
      executionId: "e-new",
      client: mockClient,
    });

    // Old stream's finalizer must NOT delete the replacement control.
    clearStreamControl("chat-1", { abortController: oldController });
    expect(getStreamControl("chat-1")).not.toBeNull();

    clearStreamControl("chat-1", { abortController: newController });
    expect(getStreamControl("chat-1")).toBeNull();
  });

  it("compare-and-clear also matches on executionId", () => {
    setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: "e-1",
      client: mockClient,
    });

    clearStreamControl("chat-1", { executionId: "e-other" });
    expect(getStreamControl("chat-1")).not.toBeNull();

    clearStreamControl("chat-1", { executionId: "e-1" });
    expect(getStreamControl("chat-1")).toBeNull();
  });

  it("unconditional clear still removes the control", () => {
    setStreamControl("chat-1", {
      abortController: new AbortController(),
      executionId: "e-1",
      client: mockClient,
    });
    clearStreamControl("chat-1");
    expect(getStreamControl("chat-1")).toBeNull();
  });
});

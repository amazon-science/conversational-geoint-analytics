import {
  useViewportStore,
  findNode,
  FLOATING_VIEWPORT_ID,
} from "@/lib/store/viewport-slice";

const splitWithState = {
  type: "split" as const,
  id: "s1",
  direction: "horizontal" as const,
  ratio: 0.5,
  children: [
    { type: "viewport" as const, id: "chat-1", viewport: "chat" as const, state: { chatId: "c-aaa" } },
    { type: "viewport" as const, id: "chat-2", viewport: "chat" as const, state: { chatId: "c-bbb" } },
  ],
};

const deepSplit = {
  type: "split" as const,
  id: "root",
  direction: "horizontal" as const,
  ratio: 0.6,
  children: [
    {
      type: "split" as const,
      id: "left",
      direction: "vertical" as const,
      ratio: 0.5,
      children: [
        { type: "viewport" as const, id: "map-1", viewport: "map" as const, state: { mapView: { longitude: 10, latitude: 20, zoom: 5 } } },
        { type: "viewport" as const, id: "plan-1", viewport: "plan" as const, state: { viewMode: "list" } },
      ],
    },
    { type: "viewport" as const, id: "chat-1", viewport: "chat" as const, state: { chatId: "c-123" } },
  ],
};

beforeEach(() => {
  useViewportStore.setState({
    layout: splitWithState,
    activeViewportId: null,
    floatingViewport: null,
  });
});

describe("setViewportState", () => {
  it("merges partial state into the target viewport node", () => {
    useViewportStore.getState().setViewportState("chat-1", { chatId: "c-new" });

    const node = findNode(useViewportStore.getState().layout, "chat-1");
    expect(node?.type).toBe("viewport");
    if (node?.type === "viewport") {
      expect(node.state).toEqual({ chatId: "c-new" });
    }
  });

  it("does not affect sibling viewport state", () => {
    useViewportStore.getState().setViewportState("chat-1", { chatId: "c-new" });

    const sibling = findNode(useViewportStore.getState().layout, "chat-2");
    expect(sibling?.type).toBe("viewport");
    if (sibling?.type === "viewport") {
      expect(sibling.state).toEqual({ chatId: "c-bbb" });
    }
  });

  it("shallow-merges with existing state (preserves unmentioned keys)", () => {
    useViewportStore.getState().setViewportState("chat-1", { chatId: "c-aaa", extra: true });
    useViewportStore.getState().setViewportState("chat-1", { chatId: "c-updated" });

    const node = findNode(useViewportStore.getState().layout, "chat-1");
    if (node?.type === "viewport") {
      expect(node.state).toEqual({ chatId: "c-updated", extra: true });
    }
  });

  it("creates state on a viewport that had no state", () => {
    useViewportStore.setState({
      layout: { type: "viewport", id: "bare", viewport: "chat" },
      activeViewportId: null,
    });

    useViewportStore.getState().setViewportState("bare", { chatId: "new-chat" });

    const node = findNode(useViewportStore.getState().layout, "bare");
    if (node?.type === "viewport") {
      expect(node.state).toEqual({ chatId: "new-chat" });
    }
  });

  it("does nothing for non-existent viewport id", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().setViewportState("nonexistent", { foo: "bar" });
    expect(useViewportStore.getState().layout).toBe(before);
  });

  it("does nothing when targeting a split node id", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().setViewportState("s1", { foo: "bar" });
    expect(useViewportStore.getState().layout).toBe(before);
  });

  it("works in deeply nested layouts", () => {
    useViewportStore.setState({ layout: deepSplit, activeViewportId: null });

    useViewportStore.getState().setViewportState("map-1", {
      mapView: { longitude: 50, latitude: 60, zoom: 10 },
    });

    const node = findNode(useViewportStore.getState().layout, "map-1");
    if (node?.type === "viewport") {
      expect(node.state).toEqual({
        mapView: { longitude: 50, latitude: 60, zoom: 10 },
      });
    }
  });
});

/**
 * A popped-out pane renders beside the layout tree, so its viewport id resolves
 * to no node. Resolving the write through findNode therefore dropped it, and a
 * popped-out chat's conversation was never recorded anywhere readable.
 */
describe("setViewportState on the popped-out pane", () => {
  it("writes to the floating viewport, which is not in the layout tree", () => {
    useViewportStore.getState().popOutViewport("chat");

    useViewportStore
      .getState()
      .setViewportState(FLOATING_VIEWPORT_ID, { chatId: "c-floating" });

    expect(useViewportStore.getState().floatingViewport).toEqual({
      type: "chat",
      state: { chatId: "c-floating" },
    });
  });

  it("shallow-merges onto the state it was popped out with", () => {
    useViewportStore
      .getState()
      .popOutViewport("plan", { viewMode: "detail", planId: "p-1" });

    useViewportStore
      .getState()
      .setViewportState(FLOATING_VIEWPORT_ID, { planId: "p-2" });

    expect(useViewportStore.getState().floatingViewport?.state).toEqual({
      viewMode: "detail",
      planId: "p-2",
    });
  });

  it("leaves the layout tree alone", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().popOutViewport("chat");

    useViewportStore
      .getState()
      .setViewportState(FLOATING_VIEWPORT_ID, { chatId: "c-floating" });

    expect(useViewportStore.getState().layout).toBe(before);
  });

  it("is a no-op when nothing is popped out", () => {
    useViewportStore
      .getState()
      .setViewportState(FLOATING_VIEWPORT_ID, { chatId: "c-floating" });
    expect(useViewportStore.getState().floatingViewport).toBeNull();
  });
});

describe("findNode (exported)", () => {
  it("finds a viewport node by id", () => {
    const node = findNode(splitWithState, "chat-2");
    expect(node?.id).toBe("chat-2");
    expect(node?.type).toBe("viewport");
  });

  it("finds a split node by id", () => {
    const node = findNode(splitWithState, "s1");
    expect(node?.id).toBe("s1");
    expect(node?.type).toBe("split");
  });

  it("returns null for missing id", () => {
    expect(findNode(splitWithState, "missing")).toBeNull();
  });

  it("finds deeply nested nodes", () => {
    const node = findNode(deepSplit, "plan-1");
    expect(node?.id).toBe("plan-1");
  });
});

describe("viewport independence across operations", () => {
  it("splitViewportAs creates new viewport with its own state", () => {
    useViewportStore.setState({
      layout: { type: "viewport", id: "v1", viewport: "chat", state: { chatId: "original" } },
      activeViewportId: null,
    });

    useViewportStore.getState().splitViewportAs("v1", "horizontal", "plan", { viewMode: "list" });

    const layout = useViewportStore.getState().layout;
    expect(layout.type).toBe("split");
    if (layout.type === "split") {
      const original = layout.children[0];
      const newVp = layout.children[1];
      if (original.type === "viewport") {
        expect(original.state).toEqual({ chatId: "original" });
      }
      if (newVp.type === "viewport") {
        expect(newVp.viewport).toBe("plan");
        expect(newVp.state).toEqual({ viewMode: "list" });
      }
    }
  });

  it("closing one viewport does not clear the other viewport's state", () => {
    useViewportStore.setState({ layout: splitWithState, activeViewportId: null });
    useViewportStore.getState().closeViewport("chat-2");

    const layout = useViewportStore.getState().layout;
    expect(layout.type).toBe("viewport");
    if (layout.type === "viewport") {
      expect(layout.id).toBe("chat-1");
      expect(layout.state).toEqual({ chatId: "c-aaa" });
    }
  });
});

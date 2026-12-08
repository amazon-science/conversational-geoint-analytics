/**
 * Contract under test — lib/store/viewport-slice.ts (useViewportStore)
 *
 * This file supplements __tests__/store/viewport-slice.test.ts, covering the
 * tree-manipulation operations on the layout (a binary tree of "split" and
 * "viewport" nodes):
 *
 *  - findNode(root, id): depth-first lookup by node id anywhere in the tree;
 *    returns the node or null.
 *  - splitViewportAs(id, direction, type, state?): replaces the viewport
 *    node with a split whose first child is the original node and whose
 *    second child is a NEW viewport of the requested type carrying the
 *    given state; ratio 0.5. No-op for missing ids or split nodes.
 *  - closeViewport(id): removes the node anywhere in the tree; the sibling
 *    is promoted into the parent split's position. Closing the only/root
 *    viewport is a no-op (a layout must always have at least one viewport).
 *  - mergeViewport(sourceId, targetId): only merges when the two nodes are
 *    direct siblings of the same split; removes source, promotes target,
 *    and makes target the active viewport. Non-siblings: no-op.
 *  - setViewportState(id, partial): shallow-merges partial into the
 *    viewport node's state; no-op for unknown ids.
 *  - setViewportStateByType(type, state): finds the FIRST viewport of the
 *    given type (depth-first) and shallow-merges the state into it; no-op
 *    when no viewport of that type exists.
 *  - resizeSplit(id, ratio): only applies to split nodes (no-op on
 *    viewport nodes), clamping ratio to [0.1, 0.9].
 *  - maximizeViewport(id) sets both maximizedViewportId and
 *    activeViewportId; unmaximizeViewport() clears only maximizedViewportId.
 *  - popOutViewport(type, state?) records a floating viewport;
 *    closeFloatingViewport() clears it.
 */
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

// A three-viewport nested layout:
//   root(split H) ── left: v1(chat)
//                 └─ right(split V) ── v2(map)
//                                   └─ v3(explorer)
const nestedLayout = (): LayoutNode => ({
  type: "split",
  id: "root",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    { type: "viewport", id: "v1", viewport: "chat" },
    {
      type: "split",
      id: "right",
      direction: "vertical",
      ratio: 0.4,
      children: [
        { type: "viewport", id: "v2", viewport: "map", state: { zoom: 3 } },
        { type: "viewport", id: "v3", viewport: "explorer" },
      ],
    },
  ],
});

beforeEach(() => {
  useViewportStore.setState({
    layout: nestedLayout(),
    layoutHydrated: true,
    activeViewportId: null,
    maximizedViewportId: null,
    floatingViewport: null,
  });
});

describe("findNode", () => {
  it("finds nodes at any depth", () => {
    const layout = useViewportStore.getState().layout;
    expect(findNode(layout, "root")?.id).toBe("root");
    expect(findNode(layout, "v1")?.id).toBe("v1");
    const v3 = findNode(layout, "v3");
    expect(v3?.type).toBe("viewport");
    if (v3?.type === "viewport") expect(v3.viewport).toBe("explorer");
  });

  it("returns null for unknown ids", () => {
    expect(findNode(useViewportStore.getState().layout, "nope")).toBeNull();
  });
});

describe("splitViewportAs", () => {
  it("splits into original + new viewport of the requested type with state", () => {
    useViewportStore
      .getState()
      .splitViewportAs("v1", "vertical", "timeline", { cursor: 7 });

    const layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("root must stay a split");
    const replaced = layout.children[0];
    expect(replaced.type).toBe("split");
    if (replaced.type !== "split") return;

    expect(replaced.direction).toBe("vertical");
    expect(replaced.ratio).toBe(0.5);
    // Original viewport preserved as first child
    expect(replaced.children[0]).toEqual({
      type: "viewport",
      id: "v1",
      viewport: "chat",
    });
    // New viewport carries requested type + state, and a fresh unique id
    const added = replaced.children[1];
    expect(added.type).toBe("viewport");
    if (added.type !== "viewport") return;
    expect(added.viewport).toBe("timeline");
    expect(added.state).toEqual({ cursor: 7 });
    expect(added.id).not.toBe("v1");
  });

  it("is a no-op for unknown ids and for split nodes", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().splitViewportAs("missing", "horizontal", "map");
    expect(useViewportStore.getState().layout).toEqual(before);

    useViewportStore.getState().splitViewportAs("right", "horizontal", "map");
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("closeViewport (nested)", () => {
  it("promotes the sibling when closing a deep viewport", () => {
    useViewportStore.getState().closeViewport("v2");

    const layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("root must stay a split");
    // "right" split collapses to just v3
    expect(layout.children[1]).toEqual({
      type: "viewport",
      id: "v3",
      viewport: "explorer",
    });
    // untouched branch preserved
    expect(layout.children[0].id).toBe("v1");
  });

  it("closing the root/only viewport is a no-op", () => {
    const solo: LayoutNode = { type: "viewport", id: "only", viewport: "chat" };
    useViewportStore.setState({ layout: solo, activeViewportId: "only" });

    useViewportStore.getState().closeViewport("only");

    expect(useViewportStore.getState().layout).toEqual(solo);
    expect(useViewportStore.getState().activeViewportId).toBe("only");
  });
});

describe("mergeViewport", () => {
  it("merges direct siblings: removes source, activates target", () => {
    useViewportStore.getState().mergeViewport("v2", "v3");

    const state = useViewportStore.getState();
    expect(state.activeViewportId).toBe("v3");
    expect(findNode(state.layout, "v2")).toBeNull();
    if (state.layout.type !== "split") throw new Error("root must stay split");
    expect(state.layout.children[1]).toEqual({
      type: "viewport",
      id: "v3",
      viewport: "explorer",
    });
  });

  it("works in either sibling order", () => {
    useViewportStore.getState().mergeViewport("v3", "v2");

    const state = useViewportStore.getState();
    expect(state.activeViewportId).toBe("v2");
    expect(findNode(state.layout, "v3")).toBeNull();
    expect(findNode(state.layout, "v2")).not.toBeNull();
  });

  it("is a no-op when nodes are not direct siblings", () => {
    const before = useViewportStore.getState().layout;
    // v1 and v2 exist but sit under different parents
    useViewportStore.getState().mergeViewport("v1", "v2");

    const state = useViewportStore.getState();
    expect(state.layout).toEqual(before);
    expect(state.activeViewportId).toBeNull();
  });

  it("is a no-op for unknown ids", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().mergeViewport("ghost-a", "ghost-b");
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("setViewportState", () => {
  it("shallow-merges partial state into the target viewport", () => {
    useViewportStore.getState().setViewportState("v2", { layer: "satellite" });

    const v2 = findNode(useViewportStore.getState().layout, "v2");
    if (v2?.type !== "viewport") throw new Error("v2 must be a viewport");
    // Existing keys preserved, new keys added
    expect(v2.state).toEqual({ zoom: 3, layer: "satellite" });
  });

  it("overwrites colliding keys with the new value", () => {
    useViewportStore.getState().setViewportState("v2", { zoom: 12 });
    const v2 = findNode(useViewportStore.getState().layout, "v2");
    if (v2?.type !== "viewport") throw new Error("v2 must be a viewport");
    expect(v2.state).toEqual({ zoom: 12 });
  });

  it("is a no-op for unknown ids", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().setViewportState("nope", { a: 1 });
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("setViewportStateByType", () => {
  it("merges state into the first viewport of the given type", () => {
    useViewportStore
      .getState()
      .setViewportStateByType("map", { center: [-122.4, 37.8] });

    const v2 = findNode(useViewportStore.getState().layout, "v2");
    if (v2?.type !== "viewport") throw new Error("v2 must be a viewport");
    expect(v2.state).toEqual({ zoom: 3, center: [-122.4, 37.8] });
  });

  it("targets the depth-first FIRST viewport when duplicates exist", () => {
    // two chat viewports: v1 (left, first in DFS) and v4
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "v1", viewport: "chat" },
          { type: "viewport", id: "v4", viewport: "chat" },
        ],
      },
    });

    useViewportStore.getState().setViewportStateByType("chat", { draft: "hi" });

    const layout = useViewportStore.getState().layout;
    const v1 = findNode(layout, "v1");
    const v4 = findNode(layout, "v4");
    if (v1?.type !== "viewport" || v4?.type !== "viewport") {
      throw new Error("both must be viewports");
    }
    expect(v1.state).toEqual({ draft: "hi" });
    expect(v4.state).toBeUndefined();
  });

  it("is a no-op when no viewport of that type exists", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().setViewportStateByType("grafana", { x: 1 });
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("resizeSplit on non-split nodes", () => {
  it("ignores resize targeting a viewport node", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().resizeSplit("v1", 0.8);
    expect(useViewportStore.getState().layout).toEqual(before);
  });

  it("clamps the ratio into [0.1, 0.9]", () => {
    useViewportStore.getState().resizeSplit("root", -0.5);
    let layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("root must be a split");
    expect(layout.ratio).toBe(0.1);

    useViewportStore.getState().resizeSplit("root", 1.4);
    layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("root must be a split");
    expect(layout.ratio).toBe(0.9);

    useViewportStore.getState().resizeSplit("root", 0.33);
    layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("root must be a split");
    expect(layout.ratio).toBe(0.33);
  });

  it("resizes a nested split without touching the root ratio", () => {
    useViewportStore.getState().resizeSplit("right", 0.75);
    const layout = useViewportStore.getState().layout;
    if (layout.type !== "split") throw new Error("root must be a split");
    expect(layout.ratio).toBe(0.5);
    const right = layout.children[1];
    if (right.type !== "split") throw new Error("right must be a split");
    expect(right.ratio).toBe(0.75);
  });
});

describe("maximize / unmaximize", () => {
  it("maximizeViewport sets both maximized and active ids", () => {
    useViewportStore.getState().maximizeViewport("v3");
    const state = useViewportStore.getState();
    expect(state.maximizedViewportId).toBe("v3");
    expect(state.activeViewportId).toBe("v3");
  });

  it("unmaximizeViewport clears only the maximized id", () => {
    useViewportStore.getState().maximizeViewport("v3");
    useViewportStore.getState().unmaximizeViewport();
    const state = useViewportStore.getState();
    expect(state.maximizedViewportId).toBeNull();
    expect(state.activeViewportId).toBe("v3");
  });
});

describe("splitViewport", () => {
  it("clones the viewport type into the new sibling and preserves the original", () => {
    useViewportStore.getState().splitViewport("v2", "horizontal");

    const layout = useViewportStore.getState().layout;
    const right = layout.type === "split" ? layout.children[1] : null;
    if (right?.type !== "split") throw new Error("right must stay a split");
    const replaced = right.children[0];
    expect(replaced.type).toBe("split");
    if (replaced.type !== "split") return;

    expect(replaced.direction).toBe("horizontal");
    expect(replaced.ratio).toBe(0.5);
    expect(replaced.children[0].id).toBe("v2");
    const added = replaced.children[1];
    if (added.type !== "viewport") throw new Error("added must be viewport");
    expect(added.viewport).toBe("map"); // clones the split viewport's type
    expect(added.id).not.toBe("v2");
  });

  it("is a no-op when targeting a split node", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().splitViewport("right", "vertical");
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("setViewportType", () => {
  it("retypes a nested viewport in place", () => {
    useViewportStore.getState().setViewportType("v3", "alerts");
    const v3 = findNode(useViewportStore.getState().layout, "v3");
    if (v3?.type !== "viewport") throw new Error("v3 must be a viewport");
    expect(v3.viewport).toBe("alerts");
  });

  it("is a no-op for unknown ids", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().setViewportType("nope", "alerts");
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("layout hydration", () => {
  it("beginLayoutHydration resets to a provisional default and drops the gate", () => {
    useViewportStore.getState().maximizeViewport("v2");
    useViewportStore.getState().popOutViewport("map");

    useViewportStore.getState().beginLayoutHydration();

    const state = useViewportStore.getState();
    expect(state.layoutHydrated).toBe(false);
    expect(state.layout).toEqual({
      type: "viewport",
      id: "default",
      viewport: "chat",
    });
    expect(state.activeViewportId).toBeNull();
    expect(state.maximizedViewportId).toBeNull();
    expect(state.floatingViewport).toBeNull();
  });

  it("completeLayoutHydration installs the layout and lifts the gate", () => {
    useViewportStore.getState().beginLayoutHydration();
    const restored = nestedLayout();
    useViewportStore.getState().completeLayoutHydration(restored);

    const state = useViewportStore.getState();
    expect(state.layoutHydrated).toBe(true);
    expect(state.layout).toEqual(restored);
  });
});

describe("loadPreset", () => {
  it("installs a deep copy of the named preset and clears active/maximized", () => {
    useViewportStore.getState().maximizeViewport("v1");
    useViewportStore.getState().loadPreset("briefing");

    const state = useViewportStore.getState();
    expect(state.activeViewportId).toBeNull();
    expect(state.maximizedViewportId).toBeNull();
    expect(state.layout.type).toBe("split");

    // Deep copy: mutating store layout must not corrupt the preset
    if (state.layout.type === "split") {
      const firstId = state.layout.children[0].id;
      useViewportStore.getState().closeViewport(firstId);
    }
    useViewportStore.getState().loadPreset("briefing");
    expect(useViewportStore.getState().layout.type).toBe("split");
  });

  it("ignores unknown preset names", () => {
    const before = useViewportStore.getState().layout;
    useViewportStore.getState().loadPreset("does-not-exist");
    expect(useViewportStore.getState().layout).toEqual(before);
  });
});

describe("setLayout / setActiveViewport", () => {
  it("setLayout replaces the tree wholesale", () => {
    const solo: LayoutNode = { type: "viewport", id: "solo", viewport: "plan" };
    useViewportStore.getState().setLayout(solo);
    expect(useViewportStore.getState().layout).toEqual(solo);
  });

  it("setActiveViewport records the id, and null clears it", () => {
    useViewportStore.getState().setActiveViewport("v1");
    expect(useViewportStore.getState().activeViewportId).toBe("v1");
    useViewportStore.getState().setActiveViewport(null);
    expect(useViewportStore.getState().activeViewportId).toBeNull();
  });
});

describe("floating viewport", () => {
  it("popOutViewport records the floating viewport type and state", () => {
    useViewportStore.getState().popOutViewport("map", { zoom: 8 });
    expect(useViewportStore.getState().floatingViewport).toEqual({
      type: "map",
      state: { zoom: 8 },
    });
  });

  it("closeFloatingViewport clears it", () => {
    useViewportStore.getState().popOutViewport("timeline");
    useViewportStore.getState().closeFloatingViewport();
    expect(useViewportStore.getState().floatingViewport).toBeNull();
  });
});

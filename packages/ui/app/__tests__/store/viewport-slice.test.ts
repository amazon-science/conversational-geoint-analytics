import { useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";

const singleViewport = {
  type: "viewport",
  id: "v1",
  viewport: "chat",
};

const splitLayout = {
  type: "split",
  id: "s1",
  direction: "horizontal",
  ratio: 0.5,
  children: [
    { type: "viewport", id: "v1", viewport: "chat" },
    { type: "viewport", id: "v2", viewport: "map" },
  ],
};

beforeEach(() => {
  useViewportStore.setState({
    layout: singleViewport,
    activeViewportId: null,
  });
});

describe("useViewportStore", () => {
  it("starts with default layout", () => {
    const state = useViewportStore.getState();
    expect(state.layout).toEqual(singleViewport);
    expect(state.activeViewportId).toBeNull();
  });

  it("sets layout", () => {
    useViewportStore.getState().setLayout(splitLayout);
    expect(useViewportStore.getState().layout).toEqual(splitLayout);
  });

  it("sets active viewport", () => {
    useViewportStore.getState().setActiveViewport("v1");
    expect(useViewportStore.getState().activeViewportId).toBe("v1");
  });

  describe("splitViewport", () => {
    it("splits a viewport into two", () => {
      useViewportStore.getState().splitViewport("v1", "horizontal");

      const layout = useViewportStore.getState().layout;
      expect(layout.type).toBe("split");
      if (layout.type === "split") {
        expect(layout.direction).toBe("horizontal");
        expect(layout.ratio).toBe(0.5);
        expect(layout.children[0]).toEqual(singleViewport);
        expect(layout.children[1].type).toBe("viewport");
        if (layout.children[1].type === "viewport") {
          expect(layout.children[1].viewport).toBe("chat");
        }
      }
    });

    it("does nothing for non-existent id", () => {
      useViewportStore.getState().splitViewport("nonexistent", "vertical");
      expect(useViewportStore.getState().layout).toEqual(singleViewport);
    });
  });

  describe("closeViewport", () => {
    it("removes a viewport from a split, promoting sibling", () => {
      useViewportStore.getState().setLayout(splitLayout);
      useViewportStore.getState().closeViewport("v1");

      const layout = useViewportStore.getState().layout;
      expect(layout.type).toBe("viewport");
      expect(layout.id).toBe("v2");
    });

    it("clears activeViewportId if closed viewport was active", () => {
      useViewportStore.getState().setLayout(splitLayout);
      useViewportStore.getState().setActiveViewport("v1");
      useViewportStore.getState().closeViewport("v1");

      expect(useViewportStore.getState().activeViewportId).toBeNull();
    });

    it("preserves activeViewportId if different viewport closed", () => {
      useViewportStore.getState().setLayout(splitLayout);
      useViewportStore.getState().setActiveViewport("v1");
      useViewportStore.getState().closeViewport("v2");

      expect(useViewportStore.getState().activeViewportId).toBe("v1");
    });
  });

  describe("resizeSplit", () => {
    it("updates ratio on a split node", () => {
      useViewportStore.getState().setLayout(splitLayout);
      useViewportStore.getState().resizeSplit("s1", 0.7);

      const layout = useViewportStore.getState().layout;
      if (layout.type === "split") {
        expect(layout.ratio).toBe(0.7);
      }
    });

    it("clamps ratio to 0.1-0.9", () => {
      useViewportStore.getState().setLayout(splitLayout);

      useViewportStore.getState().resizeSplit("s1", 0.05);
      let layout = useViewportStore.getState().layout;
      if (layout.type === "split") expect(layout.ratio).toBe(0.1);

      useViewportStore.getState().resizeSplit("s1", 0.95);
      layout = useViewportStore.getState().layout;
      if (layout.type === "split") expect(layout.ratio).toBe(0.9);
    });
  });

  describe("setViewportType", () => {
    it("changes viewport type", () => {
      useViewportStore.getState().setViewportType("v1", "map");

      const layout = useViewportStore.getState().layout;
      if (layout.type === "viewport") {
        expect(layout.viewport).toBe("map");
      }
    });

    it("changes type inside a split", () => {
      useViewportStore.getState().setLayout(splitLayout);
      useViewportStore.getState().setViewportType("v2", "outline");

      const layout = useViewportStore.getState().layout;
      if (layout.type === "split" && layout.children[1].type === "viewport") {
        expect(layout.children[1].viewport).toBe("outline");
      }
    });

    it("drops the previous type's state when switching types", () => {
      // Regression: an explorer pane focused on a structured dataset
      // (state.objectId) switched to "artifacts" carried that objectId
      // along — the artifacts viewport then injected the DATASET as a
      // fake markdown artifact ("Active Hurricanes" rendering as
      // not-markdown). Viewport state is type-scoped; switching types
      // must reset it.
      useViewportStore.getState().setLayout({
        type: "viewport",
        id: "v1",
        viewport: "explorer",
        state: { viewMode: "detail", objectId: "cedar-fc074ae00981", tab: "rows" },
      } as never);

      useViewportStore.getState().setViewportType("v1", "artifacts");

      const layout = useViewportStore.getState().layout;
      expect(layout.type).toBe("viewport");
      if (layout.type === "viewport") {
        expect(layout.viewport).toBe("artifacts");
        expect(layout.state).toBeUndefined();
      }
    });

    it("keeps state when 'switching' to the same type", () => {
      useViewportStore.getState().setLayout({
        type: "viewport",
        id: "v1",
        viewport: "explorer",
        state: { objectId: "ds-1" },
      } as never);

      useViewportStore.getState().setViewportType("v1", "explorer");

      const layout = useViewportStore.getState().layout;
      if (layout.type === "viewport") {
        expect(layout.state).toEqual({ objectId: "ds-1" });
      }
    });
  });

  describe("loadPreset", () => {
    it("loads analysis preset", () => {
      useViewportStore.getState().loadPreset("analysis");

      const layout = useViewportStore.getState().layout;
      expect(layout.type).toBe("split");
      expect(layout.id).toBe("root");
    });

    it("clears active viewport on preset load", () => {
      useViewportStore.getState().setActiveViewport("v1");
      useViewportStore.getState().loadPreset("briefing");

      expect(useViewportStore.getState().activeViewportId).toBeNull();
    });

    it("ignores unknown preset names", () => {
      useViewportStore.getState().loadPreset("nonexistent");
      expect(useViewportStore.getState().layout).toEqual(singleViewport);
    });

    it("loads a deep copy (not a reference)", () => {
      useViewportStore.getState().loadPreset("analysis");
      const layout = useViewportStore.getState().layout;

      expect(layout).not.toBe(PRESET_LAYOUTS.analysis);
      expect(layout).toEqual(PRESET_LAYOUTS.analysis);
    });
  });

  describe("layout hydration gate", () => {
    it("beginLayoutHydration resets to the default layout and gates saves", () => {
      useViewportStore.setState({
        layout: splitLayout,
        layoutHydrated: true,
        activeViewportId: "v1",
        maximizedViewportId: "v2",
      });

      useViewportStore.getState().beginLayoutHydration();

      const state = useViewportStore.getState();
      expect(state.layoutHydrated).toBe(false);
      expect(state.layout.type).toBe("viewport");
      if (state.layout.type === "viewport") {
        expect(state.layout.viewport).toBe("chat");
      }
      expect(state.activeViewportId).toBeNull();
      expect(state.maximizedViewportId).toBeNull();
    });

    it("completeLayoutHydration sets the layout and lifts the gate", () => {
      useViewportStore.getState().beginLayoutHydration();
      useViewportStore.getState().completeLayoutHydration(splitLayout);

      const state = useViewportStore.getState();
      expect(state.layoutHydrated).toBe(true);
      expect(state.layout).toEqual(splitLayout);
    });

    describe("completeLayoutHydration focus restore", () => {
      const twoExplorers = {
        type: "split",
        id: "s1",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "e1", viewport: "explorer", state: { viewMode: "detail", objectId: "ds-A" } },
          { type: "viewport", id: "e2", viewport: "explorer", state: { viewMode: "detail", objectId: "ds-B" } },
        ],
      } as never;

      beforeEach(() => {
        useSelectionStore.setState({ focus: null });
      });

      it("focuses the dataset the Explorer reopens on, as part of the hydrated state", () => {
        useViewportStore.getState().beginLayoutHydration();
        useViewportStore.getState().completeLayoutHydration(twoExplorers);

        expect(useSelectionStore.getState().focus).toEqual({ kind: "dataset", datasetId: "ds-A" });
      });

      it("keeps an existing focus", () => {
        useSelectionStore.setState({ focus: { kind: "dataset", datasetId: "ds-Z" } });
        useViewportStore.getState().completeLayoutHydration(twoExplorers);

        expect(useSelectionStore.getState().focus).toEqual({ kind: "dataset", datasetId: "ds-Z" });
      });

      it("leaves focus empty when no Explorer has a dataset open", () => {
        useViewportStore.getState().completeLayoutHydration(splitLayout);

        expect(useSelectionStore.getState().focus).toBeNull();
      });
    });

    it("completeLayoutHydration migrates a retired viewport type", () => {
      // A layout persists server-side, so a pane saved under a renamed type
      // would otherwise hydrate into "not available" with no way to recover it.
      const stored = {
        type: "split",
        id: "s1",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "v1", viewport: "seads" },
          { type: "viewport", id: "v2", viewport: "chat" },
        ],
      } as never;

      useViewportStore.getState().beginLayoutHydration();
      useViewportStore.getState().completeLayoutHydration(stored);

      const layout = useViewportStore.getState().layout as never as {
        children: { viewport: string }[];
      };
      expect(layout.children[0].viewport).toBe("capabilities");
      expect(layout.children[1].viewport).toBe("chat");
    });
  });
});

/**
 * Contract for lib/plugins/core-operators.ts
 *
 * Exports `coreOperators: Operator[]` — the built-in scriptable actions.
 *
 * Observable contract (derived from Operator type + store call sites):
 *  1. Every operator has a globally unique id (fangorn.<area>.<action>),
 *     a label, and a category matching its area (viewport/selection/
 *     settings/chat/dataset).
 *  2. Viewport operators mutate useViewportStore state:
 *     - split: turns a viewport node into a split node with two children
 *     - close: removes a pane from a split layout
 *     - set_type: changes a viewport node's content type
 *     - merge: collapses sibling panes, target becomes active
 *     - load_preset: replaces layout with the named preset
 *     - set_active: sets activeViewportId
 *     - resize: sets a split node's ratio (store clamps to [0.1, 0.9])
 *     All resolve to { status: "ok" }.
 *  3. Selection operators mutate useSelectionStore state (selection set/
 *     clear/add/remove, focus, hover, temporal range, spatial filter) and
 *     resolve { status: "ok" }. Map-presentation operators (visible
 *     datasets, layer order/style) keep their public IDs but delegate to
 *     the resolved target map's per-viewport state (#492).
 *  4. Settings operators mutate useSettingsStore (model, agent, persona,
 *     prompt template) and resolve { status: "ok" }.
 *  5. chat.create:
 *     - errors when ctx.workspace is null
 *     - without a title, opens the draft chat ("new") and creates nothing:
 *       the first send creates the session titled from that message
 *     - with a title, calls ctx.client.entmoot.createChat with it — no user
 *       or workspace id, the server takes both from the request — adds it to
 *       the message store, opens it in a chat pane, and returns
 *       { status: "ok", data }
 *     - poll() is true only when a workspace is active
 *  6. chat.send:
 *     - errors when no modelId in params AND no selected model in settings
 *     - otherwise returns ok with { chatId, content, modelId }, preferring
 *       params.modelId over the settings store value
 *  7. dataset.delete / dataset.refresh delegate to ctx.client.xylem and
 *     return ok (refresh returns the fetched object as data).
 *  8. viewport.close poll() is true only when the layout is a split.
 *
 * The zustand stores are the real ones (same-layer lib code — not mocked).
 * ctx.client (network boundary) is mocked.
 */

import { coreOperators } from "@/lib/plugins/core-operators";
import type { Operator, OperatorContext } from "@fangorn/plugins";
import {
    useViewportStore,
    findNode,
    resolveTargetMapId,
} from "@/lib/store/viewport-slice";
import { readMapState } from "@/lib/store/map-state";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useSettingsStore } from "@/lib/store/settings-slice";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import type { LayoutNode } from "@/lib/types/viewport-types";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const ops: Record<string, Operator> = Object.fromEntries(
    coreOperators.map((op) => [op.id, op]),
);

function op<P>(id: string): Operator<P> {
    const found = ops[id];
    if (!found) throw new Error(`operator not registered: ${id}`);
    return found as Operator<P>;
}

function makeCtx(overrides: Partial<OperatorContext> = {}): OperatorContext {
    return {
        client: {
            entmoot: { createChat: jest.fn() },
            xylem: { deleteDataset: jest.fn(), getWorkspaceObject: jest.fn() },
        } as unknown as OperatorContext["client"],
        workspace: null,
        selection: useSelectionStore.getState(),
        workspaceObjects: [],
        objectCapabilities: {},
        spatialObjects: [],
        temporalObjects: [],
        activeViewport: null,
        layout: useViewportStore.getState().layout,
        datasets: [],
        ...overrides,
    } as OperatorContext;
}

const singleViewport: LayoutNode = {
    type: "viewport",
    id: "v1",
    viewport: "chat",
};

const splitLayout: LayoutNode = {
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
        maximizedViewportId: null,
    });
    useSelectionStore.getState().reset();
    useSettingsStore.setState({
        selectedModelId: null,
        selectedAgentId: "chat",
        selectedPersonaId: null,
        selectedPromptTemplateId: null,
    });
    localStorage.clear();
});

// ---------------------------------------------------------------------------
// Registry shape
// ---------------------------------------------------------------------------

describe("coreOperators registry", () => {
    it("exposes operators with unique ids", () => {
        const ids = coreOperators.map((o) => o.id);
        expect(new Set(ids).size).toBe(ids.length);
        expect(ids.length).toBeGreaterThanOrEqual(28);
    });

    it("every operator has label, category, and execute", () => {
        for (const o of coreOperators) {
            expect(o.label).toBeTruthy();
            expect(o.category).toBeTruthy();
            expect(typeof o.execute).toBe("function");
        }
    });

    it("ids are namespaced under their category", () => {
        for (const o of coreOperators) {
            expect(o.id).toMatch(new RegExp(`^fangorn\\.${o.category}\\.`));
        }
    });
});

// ---------------------------------------------------------------------------
// Viewport operators
// ---------------------------------------------------------------------------

describe("viewport operators", () => {
    it("fangorn.viewport.split splits a pane in the store", async () => {
        const result = await op<{ id: string; direction: string }>(
            "fangorn.viewport.split",
        ).execute(makeCtx(), { id: "v1", direction: "vertical" });

        expect(result).toEqual({ status: "ok" });
        const layout = useViewportStore.getState().layout;
        expect(layout.type).toBe("split");
        if (layout.type === "split") {
            expect(layout.direction).toBe("vertical");
            expect(layout.children).toHaveLength(2);
            expect(layout.children[0]).toEqual(singleViewport);
        }
    });

    it("fangorn.viewport.close removes a pane from a split", async () => {
        useViewportStore.setState({ layout: splitLayout });

        const result = await op<{ id: string }>(
            "fangorn.viewport.close",
        ).execute(makeCtx(), { id: "v2" });

        expect(result).toEqual({ status: "ok" });
        expect(useViewportStore.getState().layout).toEqual({
            type: "viewport",
            id: "v1",
            viewport: "chat",
        });
    });

    it("fangorn.viewport.close poll is true only for split layouts", () => {
        const closeOp = op("fangorn.viewport.close");
        expect(closeOp.poll?.(makeCtx({ layout: splitLayout }))).toBe(true);
        expect(closeOp.poll?.(makeCtx({ layout: singleViewport }))).toBe(false);
    });

    it("fangorn.viewport.set_type changes a viewport's content type", async () => {
        const result = await op<{ id: string; type: string }>(
            "fangorn.viewport.set_type",
        ).execute(makeCtx(), { id: "v1", type: "map" });

        expect(result).toEqual({ status: "ok" });
        const layout = useViewportStore.getState().layout;
        expect(layout.type).toBe("viewport");
        if (layout.type === "viewport") {
            expect(layout.viewport).toBe("map");
        }
    });

    it("fangorn.viewport.merge collapses siblings and activates target", async () => {
        useViewportStore.setState({ layout: splitLayout });

        const result = await op<{ sourceId: string; targetId: string }>(
            "fangorn.viewport.merge",
        ).execute(makeCtx(), { sourceId: "v2", targetId: "v1" });

        expect(result).toEqual({ status: "ok" });
        const state = useViewportStore.getState();
        expect(state.layout).toEqual({
            type: "viewport",
            id: "v1",
            viewport: "chat",
        });
        expect(state.activeViewportId).toBe("v1");
    });

    it("fangorn.viewport.load_preset installs the named preset layout", async () => {
        const result = await op<{ name: string }>(
            "fangorn.viewport.load_preset",
        ).execute(makeCtx(), { name: "briefing" });

        expect(result).toEqual({ status: "ok" });
        expect(useViewportStore.getState().layout).toEqual(
            PRESET_LAYOUTS["briefing"],
        );
    });

    it("fangorn.viewport.set_active sets the active viewport id", async () => {
        const result = await op<{ id: string | null }>(
            "fangorn.viewport.set_active",
        ).execute(makeCtx(), { id: "v1" });

        expect(result).toEqual({ status: "ok" });
        expect(useViewportStore.getState().activeViewportId).toBe("v1");
    });

    it("fangorn.viewport.resize updates a split ratio (clamped by store)", async () => {
        useViewportStore.setState({ layout: splitLayout });

        const resize = op<{ id: string; ratio: number }>(
            "fangorn.viewport.resize",
        );
        const result = await resize.execute(makeCtx(), { id: "s1", ratio: 0.7 });
        expect(result).toEqual({ status: "ok" });
        let layout = useViewportStore.getState().layout;
        expect(layout.type === "split" && layout.ratio).toBe(0.7);

        await resize.execute(makeCtx(), { id: "s1", ratio: 0.99 });
        layout = useViewportStore.getState().layout;
        expect(layout.type === "split" && layout.ratio).toBe(0.9);
    });
});

// ---------------------------------------------------------------------------
// Selection operators
// ---------------------------------------------------------------------------

describe("selection operators", () => {
    it("fangorn.selection.set replaces the selected feature ids", async () => {
        const result = await op<{ featureIds: string[] }>(
            "fangorn.selection.set",
        ).execute(makeCtx(), { featureIds: ["f1", "f2"] });

        expect(result).toEqual({ status: "ok" });
        expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
            "f1",
            "f2",
        ]);
    });

    it("fangorn.selection.clear empties selection and hover", async () => {
        useSelectionStore.setState({
            selectedFeatureIds: ["f1"],
            hoveredFeatureId: "f1",
        });

        const result = await op("fangorn.selection.clear").execute(
            makeCtx(),
            undefined,
        );

        expect(result).toEqual({ status: "ok" });
        const state = useSelectionStore.getState();
        expect(state.selectedFeatureIds).toEqual([]);
        expect(state.hoveredFeatureId).toBeNull();
    });

    it("fangorn.selection.add_to_selection / remove_from_selection adjust membership", async () => {
        await op<{ featureId: string }>(
            "fangorn.selection.add_to_selection",
        ).execute(makeCtx(), { featureId: "f1" });
        await op<{ featureId: string }>(
            "fangorn.selection.add_to_selection",
        ).execute(makeCtx(), { featureId: "f2" });
        expect(useSelectionStore.getState().selectedFeatureIds).toEqual([
            "f1",
            "f2",
        ]);

        const result = await op<{ featureId: string }>(
            "fangorn.selection.remove_from_selection",
        ).execute(makeCtx(), { featureId: "f1" });
        expect(result).toEqual({ status: "ok" });
        expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["f2"]);
    });

    // Map-presentation operators delegate to the resolved target map (#492).
    function targetMapIds(): string[] {
        const state = useViewportStore.getState();
        const targetId = resolveTargetMapId(state);
        if (!targetId) return [];
        return readMapState(findNode(state.layout, targetId)).layers.map(
            (l) => l.datasetId,
        );
    }

    it("fangorn.selection.set_visible_datasets replaces the target map's layer set", async () => {
        useViewportStore.setState({ layout: splitLayout });
        const result = await op<{ ids: string[] }>(
            "fangorn.selection.set_visible_datasets",
        ).execute(makeCtx(), { ids: ["d1", "d2"] });

        expect(result).toEqual({ status: "ok" });
        expect(targetMapIds()).toEqual(["d1", "d2"]);
    });

    it("fangorn.selection.set_visible_datasets preserves an existing layer's style", async () => {
        // setTargetMapDatasets replaces the layer set but must carry over the
        // style of any id that stays visible (styleOf → prev.find(...)?.style),
        // defaulting only genuinely-new ids to "points".
        useViewportStore.setState({ layout: splitLayout });
        useViewportStore.getState().addMapLayer("v2", "d1", "heatmap");

        const result = await op<{ ids: string[] }>(
            "fangorn.selection.set_visible_datasets",
        ).execute(makeCtx(), { ids: ["d1", "d2"] });

        expect(result).toEqual({ status: "ok" });
        const state = useViewportStore.getState();
        const layers = readMapState(
            findNode(state.layout, resolveTargetMapId(state)!),
        ).layers;
        expect(layers).toEqual([
            { datasetId: "d1", style: "heatmap" },
            { datasetId: "d2", style: "points" },
        ]);
    });

    it("fangorn.selection.add_visible_dataset / remove_visible_dataset toggle a target-map layer", async () => {
        useViewportStore.setState({ layout: splitLayout });
        await op<{ datasetId: string }>(
            "fangorn.selection.add_visible_dataset",
        ).execute(makeCtx(), { datasetId: "d1" });
        expect(targetMapIds()).toEqual(["d1"]);

        const result = await op<{ datasetId: string }>(
            "fangorn.selection.remove_visible_dataset",
        ).execute(makeCtx(), { datasetId: "d1" });
        expect(result).toEqual({ status: "ok" });
        expect(targetMapIds()).toEqual([]);
    });

    it("map-presentation operators are no-ops when no map exists", async () => {
        // singleViewport layout (chat only) — nothing to mutate, still ok.
        const result = await op<{ datasetId: string }>(
            "fangorn.selection.add_visible_dataset",
        ).execute(makeCtx(), { datasetId: "d1" });
        expect(result).toEqual({ status: "ok" });
        expect(targetMapIds()).toEqual([]);
    });

    it("fangorn.selection.set_focus / clear_focus manage the focused entity", async () => {
        const focus = { kind: "dataset", datasetId: "d1" } as const;
        await op<{ focus: unknown }>("fangorn.selection.set_focus").execute(
            makeCtx(),
            { focus },
        );
        expect(useSelectionStore.getState().focus).toEqual(focus);

        const result = await op("fangorn.selection.clear_focus").execute(
            makeCtx(),
            undefined,
        );
        expect(result).toEqual({ status: "ok" });
        expect(useSelectionStore.getState().focus).toBeNull();
    });

    it("fangorn.selection.set_hovered_feature sets and clears hover", async () => {
        const hoverOp = op<{ featureId: string | null }>(
            "fangorn.selection.set_hovered_feature",
        );
        await hoverOp.execute(makeCtx(), { featureId: "f9" });
        expect(useSelectionStore.getState().hoveredFeatureId).toBe("f9");

        const result = await hoverOp.execute(makeCtx(), { featureId: null });
        expect(result).toEqual({ status: "ok" });
        expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();
    });

    it("fangorn.selection.reorder_dataset moves a target-map layer in stacking order", async () => {
        useViewportStore.setState({ layout: splitLayout });
        for (const id of ["a", "b", "c"]) {
            useViewportStore.getState().addMapLayer("v2", id);
        }

        const result = await op<{ fromIndex: number; toIndex: number }>(
            "fangorn.selection.reorder_dataset",
        ).execute(makeCtx(), { fromIndex: 0, toIndex: 2 });

        expect(result).toEqual({ status: "ok" });
        expect(targetMapIds()).toEqual(["b", "c", "a"]);
    });

    it("fangorn.selection.set_layer_style records the target-map render style", async () => {
        useViewportStore.setState({ layout: splitLayout });
        const result = await op<{ datasetId: string; style: string }>(
            "fangorn.selection.set_layer_style",
        ).execute(makeCtx(), { datasetId: "d1", style: "heatmap" });

        expect(result).toEqual({ status: "ok" });
        const state = useViewportStore.getState();
        const layers = readMapState(
            findNode(state.layout, resolveTargetMapId(state)!),
        ).layers;
        expect(layers).toEqual([{ datasetId: "d1", style: "heatmap" }]);
    });

    it("fangorn.selection.set_temporal_range sets and clears the range", async () => {
        const rangeOp = op<{ range: [string, string] | null }>(
            "fangorn.selection.set_temporal_range",
        );
        await rangeOp.execute(makeCtx(), {
            range: ["2026-01-01", "2026-02-01"],
        });
        expect(useSelectionStore.getState().temporalRange).toEqual([
            "2026-01-01",
            "2026-02-01",
        ]);

        const result = await rangeOp.execute(makeCtx(), { range: null });
        expect(result).toEqual({ status: "ok" });
        expect(useSelectionStore.getState().temporalRange).toBeNull();
    });

    it("fangorn.selection.set_spatial_filter sets the filter object", async () => {
        const filter = { type: "Polygon", coordinates: [] };
        const result = await op<{ filter: Record<string, unknown> | null }>(
            "fangorn.selection.set_spatial_filter",
        ).execute(makeCtx(), { filter });

        expect(result).toEqual({ status: "ok" });
        expect(useSelectionStore.getState().spatialFilter).toEqual(filter);
    });
});

// ---------------------------------------------------------------------------
// Settings operators
// ---------------------------------------------------------------------------

describe("settings operators", () => {
    it("fangorn.settings.set_model updates the selected model", async () => {
        const result = await op<{ modelId: string | null }>(
            "fangorn.settings.set_model",
        ).execute(makeCtx(), { modelId: "model-a" });

        expect(result).toEqual({ status: "ok" });
        expect(useSettingsStore.getState().selectedModelId).toBe("model-a");
    });

    it("fangorn.settings.set_model coerces a null modelId to no selection", async () => {
        useSettingsStore.setState({ selectedModelId: "model-a" });

        const result = await op<{ modelId: string | null }>(
            "fangorn.settings.set_model",
        ).execute(makeCtx(), { modelId: null });

        expect(result).toEqual({ status: "ok" });
        // params.modelId ?? "" yields "", which the store normalizes back to null
        expect(useSettingsStore.getState().selectedModelId).toBeNull();
    });

    it("fangorn.settings.set_persona updates the persona id", async () => {
        const result = await op<{ personaId: string | null }>(
            "fangorn.settings.set_persona",
        ).execute(makeCtx(), { personaId: "persona-1" });

        expect(result).toEqual({ status: "ok" });
        expect(useSettingsStore.getState().selectedPersonaId).toBe("persona-1");
    });

    it("fangorn.settings.set_prompt_template updates the template id", async () => {
        const result = await op<{ templateId: string | null }>(
            "fangorn.settings.set_prompt_template",
        ).execute(makeCtx(), { templateId: "tmpl-1" });

        expect(result).toEqual({ status: "ok" });
        expect(useSettingsStore.getState().selectedPromptTemplateId).toBe(
            "tmpl-1",
        );
    });
});

// ---------------------------------------------------------------------------
// Chat operators
// ---------------------------------------------------------------------------

describe("fangorn.chat.create", () => {
    const chatCreate = op<{ title?: string }>(
        "fangorn.chat.create",
    );
    const workspace = { id: "ws-1", name: "Workspace" } as never;

    it("errors when no workspace is active", async () => {
        const result = await chatCreate.execute(makeCtx({ workspace: null }), {});
        expect(result).toEqual({
            status: "error",
            message: "No active workspace",
        });
    });

    it("creates a chat with the given title and returns it", async () => {
        const ctx = makeCtx({ workspace });
        const chat = { chat_id: "c1", title: "Ops" };
        (ctx.client.entmoot.createChat as jest.Mock).mockResolvedValue(chat);

        const result = await chatCreate.execute(ctx, { title: "Ops" });

        expect(result).toEqual({ status: "ok", data: chat });
        expect(ctx.client.entmoot.createChat).toHaveBeenCalledWith({
            title: "Ops",
        });
    });

    it("without a title, creates nothing until the first send", async () => {
        const ctx = makeCtx({ workspace });

        const result = await chatCreate.execute(ctx, {});

        expect(result).toEqual({ status: "ok" });
        expect(ctx.client.entmoot.createChat).not.toHaveBeenCalled();
    });

    it("poll is true only when a workspace is active", () => {
        expect(chatCreate.poll?.(makeCtx({ workspace }))).toBe(true);
        expect(chatCreate.poll?.(makeCtx({ workspace: null }))).toBe(false);
    });
});

describe("fangorn.chat.send", () => {
    const chatSend = op<{ chatId: string; content: string; modelId?: string }>(
        "fangorn.chat.send",
    );

    it("errors when no model is selected anywhere", async () => {
        const result = await chatSend.execute(makeCtx(), {
            chatId: "c1",
            content: "hi",
        });
        expect(result).toEqual({ status: "error", message: "No model selected" });
    });

    it("uses the explicit modelId param when provided", async () => {
        useSettingsStore.setState({ selectedModelId: "settings-model" });

        const result = await chatSend.execute(makeCtx(), {
            chatId: "c1",
            content: "hi",
            modelId: "param-model",
        });

        expect(result).toEqual({
            status: "ok",
            data: { chatId: "c1", content: "hi", modelId: "param-model" },
        });
    });

    it("falls back to the settings store model", async () => {
        useSettingsStore.setState({ selectedModelId: "settings-model" });

        const result = await chatSend.execute(makeCtx(), {
            chatId: "c2",
            content: "yo",
        });

        expect(result).toEqual({
            status: "ok",
            data: { chatId: "c2", content: "yo", modelId: "settings-model" },
        });
    });
});

// ---------------------------------------------------------------------------
// Dataset operators
// ---------------------------------------------------------------------------

describe("dataset operators", () => {
    it("fangorn.dataset.delete deletes via the xylem client", async () => {
        const ctx = makeCtx();
        (ctx.client.xylem.deleteDataset as jest.Mock).mockResolvedValue(
            undefined,
        );

        const result = await op<{ datasetId: string }>(
            "fangorn.dataset.delete",
        ).execute(ctx, { datasetId: "d1" });

        expect(result).toEqual({ status: "ok" });
        expect(ctx.client.xylem.deleteDataset).toHaveBeenCalledWith("d1");
    });

    it("fangorn.dataset.delete propagates client failures", async () => {
        const ctx = makeCtx();
        (ctx.client.xylem.deleteDataset as jest.Mock).mockRejectedValue(
            new Error("boom"),
        );

        await expect(
            op<{ datasetId: string }>("fangorn.dataset.delete").execute(ctx, {
                datasetId: "d1",
            }),
        ).rejects.toThrow("boom");
    });

    it("fangorn.dataset.refresh returns the re-fetched object as data", async () => {
        const ctx = makeCtx();
        const obj = { id: "d1", name: "Ships" };
        (ctx.client.xylem.getWorkspaceObject as jest.Mock).mockResolvedValue(
            obj,
        );

        const result = await op<{ datasetId: string }>(
            "fangorn.dataset.refresh",
        ).execute(ctx, { datasetId: "d1" });

        expect(result).toEqual({ status: "ok", data: obj });
        expect(ctx.client.xylem.getWorkspaceObject).toHaveBeenCalledWith("d1");
    });
});

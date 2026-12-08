/**
 * Contract: every core operator the command palette lists does what it
 * says, with inputs the palette can supply; every other one is hidden.
 *
 * EXPECTED is written independently of core-operators.ts: one row per
 * registered operator id, keyed by id with its real label, saying how the
 * palette treats it:
 *   - "direct": listed, runs at once (no params, or `palette.params(ctx)`);
 *   - "prompt": listed, asks the user to pick one of `prompt.choices(ctx)`;
 *   - "hidden": `palette: false`, never listed (scripts can still run it).
 * A registry/table mismatch fails, so a new operator must declare one.
 *
 * Every listed command is then run the way the palette runs it, from a
 * known starting state, and its advertised effect is asserted.
 *
 * Stores are real; ctx.client (network boundary) is mocked.
 */

import { coreOperators } from "@/lib/plugins/core-operators";
import type { Operator, OperatorContext } from "@fangorn/plugins";
import {
    useViewportStore,
    findNode,
} from "@/lib/store/viewport-slice";
import { readMapState } from "@/lib/store/map-state";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useMessageStore } from "@/lib/store/message/message-slice";
import {
    directParams,
    isPaletteListed,
    boundShortcut,
} from "@/lib/plugins/palette-commands";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import type { LayoutNode } from "@/lib/types/viewport-types";

jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));

type Treatment = "direct" | "prompt" | "hidden";

const EXPECTED: Record<string, { label: string; palette: Treatment }> = {
    "fangorn.viewport.split": { label: "Split Viewport", palette: "prompt" },
    "fangorn.viewport.close": { label: "Close Viewport", palette: "direct" },
    "fangorn.viewport.set_type": { label: "Set Viewport Type", palette: "hidden" },
    "fangorn.viewport.merge": { label: "Merge Viewport", palette: "hidden" },
    "fangorn.viewport.load_preset": { label: "Load Layout Preset", palette: "prompt" },
    "fangorn.viewport.set_active": { label: "Set Active Viewport", palette: "hidden" },
    "fangorn.viewport.resize": { label: "Resize Split", palette: "hidden" },
    "fangorn.selection.set": { label: "Set Selection", palette: "hidden" },
    "fangorn.selection.clear": { label: "Clear Selection", palette: "direct" },
    "fangorn.selection.set_visible_datasets": { label: "Set Visible Datasets", palette: "hidden" },
    "fangorn.selection.add_visible_dataset": { label: "Show Dataset on Map", palette: "prompt" },
    "fangorn.selection.remove_visible_dataset": { label: "Hide Dataset from Map", palette: "prompt" },
    "fangorn.selection.set_focus": { label: "Set Focus", palette: "hidden" },
    "fangorn.selection.clear_focus": { label: "Clear Focus", palette: "direct" },
    "fangorn.selection.set_hovered_feature": { label: "Set Hovered Feature", palette: "hidden" },
    "fangorn.selection.reorder_dataset": { label: "Reorder Layer", palette: "hidden" },
    "fangorn.selection.set_layer_style": { label: "Set Layer Style", palette: "hidden" },
    "fangorn.selection.add_to_selection": { label: "Add to Selection", palette: "hidden" },
    "fangorn.selection.remove_from_selection": { label: "Remove from Selection", palette: "hidden" },
    "fangorn.selection.set_temporal_range": { label: "Set Temporal Range", palette: "hidden" },
    "fangorn.selection.set_spatial_filter": { label: "Set Spatial Filter", palette: "hidden" },
    "fangorn.settings.set_model": { label: "Set Model", palette: "hidden" },
    "fangorn.settings.set_persona": { label: "Set Persona", palette: "hidden" },
    "fangorn.settings.set_prompt_template": { label: "Set Prompt Template", palette: "hidden" },
    "fangorn.chat.create": { label: "New Chat", palette: "direct" },
    "fangorn.chat.send": { label: "Send Message", palette: "hidden" },
    "fangorn.dataset.delete": { label: "Delete Dataset", palette: "hidden" },
    "fangorn.dataset.refresh": { label: "Refresh Dataset", palette: "hidden" },
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const byId: Record<string, Operator> = Object.fromEntries(
    coreOperators.map((o) => [o.id, o]),
);

const workspace = { id: "ws-1", name: "Workspace" } as never;

function makeCtx(overrides: Partial<OperatorContext> = {}): OperatorContext {
    const vs = useViewportStore.getState();
    return {
        client: {
            entmoot: { createChat: jest.fn() },
            xylem: { deleteDataset: jest.fn(), getWorkspaceObject: jest.fn() },
        } as unknown as OperatorContext["client"],
        workspace: null,
        selection: {
            ...useSelectionStore.getState(),
            visibleDatasetIds: [],
            datasetLayerStyles: {},
            datasetOrder: [],
        },
        workspaceObjects: [],
        objectCapabilities: {},
        spatialObjects: [],
        temporalObjects: [],
        activeViewport: vs.activeViewportId
            ? { id: vs.activeViewportId, type: "unknown" }
            : null,
        layout: vs.layout,
        datasets: [],
        ...overrides,
    } as OperatorContext;
}

/** Run `op` the way the palette does: direct params, or a chosen value. */
async function runFromPalette(
    op: Operator,
    ctx: OperatorContext,
    choice?: string,
) {
    expect(isPaletteListed(op, ctx)).toBe(true);
    const prompt = op.palette ? op.palette.prompt : undefined;
    if (prompt) {
        const choices = prompt.choices(ctx);
        const picked = choices.find((c) => c.value === choice) ?? choices[0];
        return op.execute(ctx, prompt.toParams(picked.value, ctx));
    }
    return op.execute(ctx, directParams(op, ctx));
}

const single: LayoutNode = { type: "viewport", id: "v1", viewport: "chat" };
const split: LayoutNode = {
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
        layout: single,
        activeViewportId: null,
        maximizedViewportId: null,
        floatingViewport: null,
    });
    useSelectionStore.getState().reset();
    useMessageStore.setState({ chats: [] });
});

// ---------------------------------------------------------------------------
// The table matches the registry
// ---------------------------------------------------------------------------

describe("palette treatment of every core operator", () => {
    it("has a row for exactly the registered operators, with their labels", () => {
        expect(Object.keys(byId).sort()).toEqual(Object.keys(EXPECTED).sort());
        for (const [id, row] of Object.entries(EXPECTED)) {
            expect([id, byId[id].label]).toEqual([id, row.label]);
        }
    });

    it.each(Object.entries(EXPECTED))("%s is %s", (id, row) => {
        const op = byId[id];
        const treatment: Treatment =
            op.palette === false
                ? "hidden"
                : op.palette?.prompt
                  ? "prompt"
                  : "direct";
        expect(treatment).toBe(row.palette);
    });

    it("a hidden operator is never listed", () => {
        const ctx = makeCtx({ workspace, layout: split });
        for (const [id, row] of Object.entries(EXPECTED)) {
            if (row.palette === "hidden") {
                expect([id, isPaletteListed(byId[id], ctx)]).toEqual([id, false]);
            }
        }
    });

    it("a direct operator with no palette params declares no required inputs", () => {
        for (const [id, row] of Object.entries(EXPECTED)) {
            const op = byId[id];
            if (row.palette !== "direct" || (op.palette && op.palette.params)) {
                continue;
            }
            const required = (op.schema?.required as string[] | undefined) ?? [];
            expect([id, required]).toEqual([id, []]);
        }
    });
});

// ---------------------------------------------------------------------------
// Each listed command's effect
// ---------------------------------------------------------------------------

describe("listed commands do what they show", () => {
    it("Split Viewport splits the only pane in the chosen direction", async () => {
        const ctx = makeCtx();
        const op = byId["fangorn.viewport.split"];
        expect(op.palette && op.palette.prompt?.choices(ctx).map((c) => c.label))
            .toEqual(["Horizontal", "Vertical"]);

        await runFromPalette(op, ctx, "vertical");

        const layout = useViewportStore.getState().layout;
        expect(layout.type).toBe("split");
        expect(layout.type === "split" && layout.direction).toBe("vertical");
        expect(findNode(layout, "v1")).not.toBeNull();
    });

    it("Split Viewport splits the active pane of a split layout", async () => {
        useViewportStore.setState({ layout: split, activeViewportId: "v2" });
        await runFromPalette(byId["fangorn.viewport.split"], makeCtx(), "horizontal");
        const layout = useViewportStore.getState().layout;
        const right = layout.type === "split" ? layout.children[1] : null;
        expect(right?.type).toBe("split");
    });

    it("Split Viewport is not listed with no active pane in a split layout", () => {
        useViewportStore.setState({ layout: split, activeViewportId: null });
        expect(isPaletteListed(byId["fangorn.viewport.split"], makeCtx())).toBe(false);
    });

    it("Close Viewport closes the active pane", async () => {
        useViewportStore.setState({ layout: split, activeViewportId: "v2" });
        await runFromPalette(byId["fangorn.viewport.close"], makeCtx());
        const layout = useViewportStore.getState().layout;
        expect(findNode(layout, "v2")).toBeNull();
        expect(findNode(layout, "v1")).not.toBeNull();
    });

    it("Close Viewport is not listed without an active pane or a split", () => {
        const op = byId["fangorn.viewport.close"];
        useViewportStore.setState({ layout: split, activeViewportId: null });
        expect(isPaletteListed(op, makeCtx())).toBe(false);
        useViewportStore.setState({ layout: single, activeViewportId: "v1" });
        expect(isPaletteListed(op, makeCtx())).toBe(false);
    });

    it("Load Layout Preset offers every preset and loads the chosen one", async () => {
        const op = byId["fangorn.viewport.load_preset"];
        const ctx = makeCtx();
        expect(op.palette && op.palette.prompt?.choices(ctx).map((c) => c.value))
            .toEqual(Object.keys(PRESET_LAYOUTS));

        await runFromPalette(op, ctx, "briefing");

        expect(useViewportStore.getState().layout).toEqual(PRESET_LAYOUTS.briefing);
    });

    it("Clear Selection clears the selection", async () => {
        useSelectionStore.getState().setSelection(["f1", "f2"]);
        await runFromPalette(byId["fangorn.selection.clear"], makeCtx());
        expect(useSelectionStore.getState().selectedFeatureIds).toEqual([]);
    });

    it("Clear Focus clears the focus", async () => {
        useSelectionStore.getState().setFocus({ kind: "dataset", datasetId: "d1" });
        await runFromPalette(byId["fangorn.selection.clear_focus"], makeCtx());
        expect(useSelectionStore.getState().focus).toBeNull();
    });

    it("Show Dataset on Map offers hidden spatial objects and shows the chosen one", async () => {
        useViewportStore.setState({ layout: split });
        const op = byId["fangorn.selection.add_visible_dataset"];
        const ships = { id: "d1", title: "Ships" } as never;
        const ports = { id: "d2", title: "Ports" } as never;
        const ctx = makeCtx({
            spatialObjects: [ships, ports],
            workspaceObjects: [ships, ports],
            selection: { ...makeCtx().selection, visibleDatasetIds: ["d2"] },
        });
        expect(op.palette && op.palette.prompt?.choices(ctx)).toEqual([
            { value: "d1", label: "Ships" },
        ]);

        await runFromPalette(op, ctx, "d1");

        const map = findNode(useViewportStore.getState().layout, "v2");
        expect(readMapState(map).layers.map((l) => l.datasetId)).toContain("d1");
    });

    it("Show Dataset on Map is not listed without a map", () => {
        const ctx = makeCtx({ spatialObjects: [{ id: "d1" } as never] });
        expect(isPaletteListed(byId["fangorn.selection.add_visible_dataset"], ctx))
            .toBe(false);
    });

    it("Hide Dataset from Map offers shown datasets and hides the chosen one", async () => {
        useViewportStore.setState({ layout: split });
        useViewportStore.getState().addMapLayer("v2", "d1");
        const op = byId["fangorn.selection.remove_visible_dataset"];
        const ctx = makeCtx({
            workspaceObjects: [{ id: "d1", title: "Ships" } as never],
            selection: { ...makeCtx().selection, visibleDatasetIds: ["d1"] },
        });
        expect(op.palette && op.palette.prompt?.choices(ctx)).toEqual([
            { value: "d1", label: "Ships" },
        ]);

        await runFromPalette(op, ctx, "d1");

        const map = findNode(useViewportStore.getState().layout, "v2");
        expect(readMapState(map).layers).toEqual([]);
    });

    describe("New Chat", () => {
        it("is not listed without a workspace", () => {
            expect(isPaletteListed(byId["fangorn.chat.create"], makeCtx())).toBe(false);
        });

        // The draft chat: the first send creates the session, titled from
        // that message (Entmoot never retitles an existing session).
        it("opens the draft chat in the chat pane and creates no session", async () => {
            const ctx = makeCtx({ workspace });
            await runFromPalette(byId["fangorn.chat.create"], ctx);

            expect(ctx.client.entmoot.createChat).not.toHaveBeenCalled();
            expect(useMessageStore.getState().chats).toEqual([]);
            const pane = findNode(useViewportStore.getState().layout, "v1");
            expect(pane?.type === "viewport" && pane.state?.chatId).toBe("new");
        });

        it("opens it in the popped-out chat when there is one", async () => {
            useViewportStore.setState({ floatingViewport: { type: "chat", state: {} } });
            await runFromPalette(byId["fangorn.chat.create"], makeCtx({ workspace }));
            expect(useViewportStore.getState().floatingViewport?.state?.chatId)
                .toBe("new");
        });

        it("pops out a chat when the layout has no chat pane", async () => {
            useViewportStore.setState({
                layout: { type: "viewport", id: "m1", viewport: "map" },
            });
            await runFromPalette(byId["fangorn.chat.create"], makeCtx({ workspace }));
            expect(useViewportStore.getState().floatingViewport).toEqual({
                type: "chat",
                state: { chatId: "new" },
            });
        });

        it("with a title (scripts), creates the chat, lists it and opens it", async () => {
            const chat = { chat_id: "c-new", title: "Ops" };
            const ctx = makeCtx({ workspace });
            (ctx.client.entmoot.createChat as jest.Mock).mockResolvedValue(chat);

            await byId["fangorn.chat.create"].execute(ctx, { title: "Ops" });

            expect(ctx.client.entmoot.createChat).toHaveBeenCalledWith({
                title: "Ops",
            });
            expect(useMessageStore.getState().chats[0]).toEqual(chat);
            const pane = findNode(useViewportStore.getState().layout, "v1");
            expect(pane?.type === "viewport" && pane.state?.chatId).toBe("c-new");
        });
    });

    it("Send Message is hidden: it would only return data, not send", () => {
        const op = byId["fangorn.chat.send"];
        expect(op.palette).toBe(false);
        expect(boundShortcut(op)).toBeUndefined();
    });
});

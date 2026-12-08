"use client";

/**
 * Core operators — built-in scriptable actions wrapping Zustand store methods.
 *
 * Every operator here is invocable from plugins or scripts. The command
 * palette lists only those whose inputs it can supply (see each operator's
 * `palette` field): commands with no inputs run directly, a few prompt for
 * their one input, and the rest are hidden (`palette: false`).
 */

import type { Operator, OperatorContext } from "@fangorn/plugins";
import {
    useViewportStore,
    findNode,
    findViewportByType,
    resolveTargetMapId,
    FLOATING_VIEWPORT_ID,
} from "@/lib/store/viewport-slice";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import type { EntityFocus } from "@/lib/store/selection-slice";
import {
    showDatasetOnTargetMap,
    hideDatasetFromTargetMap,
    setTargetMapDatasets,
    setLayerStyleOnTargetMap,
    reorderTargetMapLayer,
} from "@/lib/store/map-target";
import { useSettingsStore } from "@/lib/store/settings-slice";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import type { SplitDirection, ViewportType } from "@/lib/types/viewport-types";
import type { ChatSession } from "@/lib/types";

// Palette helpers

/**
 * The viewport pane a palette command acts on: the active pane, or the only
 * pane when the layout has one. Null when neither resolves.
 */
function targetPaneId(ctx: OperatorContext): string | null {
    const activeId = ctx.activeViewport?.id;
    if (activeId && findNode(ctx.layout, activeId)?.type === "viewport") {
        return activeId;
    }
    return ctx.layout.type === "viewport" ? ctx.layout.id : null;
}

function objectLabel(ctx: OperatorContext, id: string): string {
    const obj = ctx.workspaceObjects.find((o) => o.id === id);
    return obj?.title || id;
}

function titleCase(name: string): string {
    return name.charAt(0).toUpperCase() + name.slice(1);
}

/** The chat id a chat pane shows as an unsent draft chat. */
const NEW_CHAT_ID = "new";

/**
 * Show a chat in the UI: the popped-out chat if there is one, else the
 * active chat pane, else the first chat pane, else a new popped-out chat.
 */
function openChat(chatId: string): void {
    const vs = useViewportStore.getState();
    if (vs.floatingViewport?.type === "chat") {
        vs.setViewportState(FLOATING_VIEWPORT_ID, { chatId });
        return;
    }
    const active = vs.activeViewportId
        ? findNode(vs.layout, vs.activeViewportId)
        : null;
    const pane =
        active?.type === "viewport" && active.viewport === "chat"
            ? active
            : findViewportByType(vs.layout, "chat");
    if (pane) {
        vs.setViewportState(pane.id, { chatId });
    } else {
        vs.popOutViewport("chat", { chatId });
    }
}

// Viewport operators

const viewportSplit: Operator<{ id: string; direction: SplitDirection }> = {
    id: "fangorn.viewport.split",
    label: "Split Viewport",
    category: "viewport",
    description: "Split a viewport horizontally or vertically",
    schema: {
        type: "object",
        properties: {
            id: { type: "string" },
            direction: { type: "string", enum: ["horizontal", "vertical"] },
        },
        required: ["id", "direction"],
    },
    async execute(_ctx, params) {
        useViewportStore.getState().splitViewport(params.id, params.direction);
        return { status: "ok" };
    },
    palette: {
        prompt: {
            placeholder: "Split the active viewport...",
            choices: (ctx) =>
                targetPaneId(ctx)
                    ? [
                          { value: "horizontal", label: "Horizontal" },
                          { value: "vertical", label: "Vertical" },
                      ]
                    : [],
            toParams: (value, ctx) => ({
                id: targetPaneId(ctx) ?? "",
                direction: value as SplitDirection,
            }),
        },
    },
};

const viewportClose: Operator<{ id: string }> = {
    id: "fangorn.viewport.close",
    label: "Close Viewport",
    category: "viewport",
    description: "Close a viewport pane",
    async execute(_ctx, params) {
        useViewportStore.getState().closeViewport(params.id);
        return { status: "ok" };
    },
    poll(ctx) {
        return ctx.layout.type === "split";
    },
    palette: {
        // Closes the active pane; without one there is nothing to close.
        params: (ctx) => {
            const id = ctx.activeViewport?.id;
            return id && findNode(ctx.layout, id)?.type === "viewport"
                ? { id }
                : null;
        },
    },
};

const viewportSetType: Operator<{ id: string; type: ViewportType }> = {
    id: "fangorn.viewport.set_type",
    label: "Set Viewport Type",
    category: "viewport",
    description: "Change a viewport's content type",
    async execute(_ctx, params) {
        useViewportStore.getState().setViewportType(params.id, params.type);
        return { status: "ok" };
    },
    // Each viewport header has its own type picker.
    palette: false,
};

const viewportMerge: Operator<{ sourceId: string; targetId: string }> = {
    id: "fangorn.viewport.merge",
    label: "Merge Viewport",
    category: "viewport",
    description: "Merge one viewport into another",
    async execute(_ctx, params) {
        useViewportStore.getState().mergeViewport(params.sourceId, params.targetId);
        return { status: "ok" };
    },
    palette: false,
};

const viewportLoadPreset: Operator<{ name: string }> = {
    id: "fangorn.viewport.load_preset",
    label: "Load Layout Preset",
    category: "viewport",
    description: "Load a predefined viewport layout",
    schema: {
        type: "object",
        properties: {
            name: { type: "string", enum: ["analysis", "briefing", "builder"] },
        },
        required: ["name"],
    },
    async execute(_ctx, params) {
        useViewportStore.getState().loadPreset(params.name);
        return { status: "ok" };
    },
    palette: {
        prompt: {
            placeholder: "Choose a layout preset...",
            choices: () =>
                Object.keys(PRESET_LAYOUTS).map((name) => ({
                    value: name,
                    label: titleCase(name),
                })),
            toParams: (value) => ({ name: value }),
        },
    },
};

const viewportSetActive: Operator<{ id: string | null }> = {
    id: "fangorn.viewport.set_active",
    label: "Set Active Viewport",
    category: "viewport",
    async execute(_ctx, params) {
        useViewportStore.getState().setActiveViewport(params.id);
        return { status: "ok" };
    },
    palette: false,
};

const viewportResize: Operator<{ id: string; ratio: number }> = {
    id: "fangorn.viewport.resize",
    label: "Resize Split",
    category: "viewport",
    async execute(_ctx, params) {
        useViewportStore.getState().resizeSplit(params.id, params.ratio);
        return { status: "ok" };
    },
    palette: false,
};

// Selection operators

const selectionSet: Operator<{ featureIds: string[] }> = {
    id: "fangorn.selection.set",
    label: "Set Selection",
    category: "selection",
    description: "Select specific features by ID",
    async execute(_ctx, params) {
        useSelectionStore.getState().setSelection(params.featureIds);
        return { status: "ok" };
    },
    palette: false,
};

const selectionClear: Operator = {
    id: "fangorn.selection.clear",
    label: "Clear Selection",
    category: "selection",
    description: "Deselect all features",
    shortcut: "escape",
    async execute() {
        useSelectionStore.getState().clearSelection();
        return { status: "ok" };
    },
};

// Map-presentation operators keep their public IDs for compatibility but
// delegate to the resolved target map's per-viewport state.
const selectionSetVisibleDatasets: Operator<{ ids: string[] }> = {
    id: "fangorn.selection.set_visible_datasets",
    label: "Set Visible Datasets",
    category: "selection",
    description: "Set which datasets are visible on the map",
    async execute(_ctx, params) {
        setTargetMapDatasets(params.ids);
        return { status: "ok" };
    },
    palette: false,
};

const selectionAddVisibleDataset: Operator<{ datasetId: string }> = {
    id: "fangorn.selection.add_visible_dataset",
    label: "Show Dataset on Map",
    category: "selection",
    description: "Add a dataset to the map as a visible layer",
    async execute(_ctx, params) {
        showDatasetOnTargetMap(params.datasetId);
        return { status: "ok" };
    },
    palette: {
        prompt: {
            placeholder: "Choose a dataset to show...",
            // Only spatial objects not already shown, and only with a map.
            choices: (ctx) =>
                resolveTargetMapId()
                    ? ctx.spatialObjects
                          .filter(
                              (o) => !ctx.selection.visibleDatasetIds.includes(o.id),
                          )
                          .map((o) => ({ value: o.id, label: objectLabel(ctx, o.id) }))
                    : [],
            toParams: (value) => ({ datasetId: value }),
        },
    },
};

const selectionRemoveVisibleDataset: Operator<{ datasetId: string }> = {
    id: "fangorn.selection.remove_visible_dataset",
    label: "Hide Dataset from Map",
    category: "selection",
    description: "Remove a dataset layer from the map",
    async execute(_ctx, params) {
        hideDatasetFromTargetMap(params.datasetId);
        return { status: "ok" };
    },
    palette: {
        prompt: {
            placeholder: "Choose a dataset to hide...",
            choices: (ctx) =>
                ctx.selection.visibleDatasetIds.map((id) => ({
                    value: id,
                    label: objectLabel(ctx, id),
                })),
            toParams: (value) => ({ datasetId: value }),
        },
    },
};

const selectionSetFocus: Operator<{ focus: EntityFocus }> = {
    id: "fangorn.selection.set_focus",
    label: "Set Focus",
    category: "selection",
    description: "Set the focused entity (shown in data table, timeline, properties)",
    async execute(_ctx, params) {
        useSelectionStore.getState().setFocus(params.focus);
        return { status: "ok" };
    },
    palette: false,
};

const selectionClearFocus: Operator = {
    id: "fangorn.selection.clear_focus",
    label: "Clear Focus",
    category: "selection",
    description: "Clear the focused entity",
    async execute() {
        useSelectionStore.getState().setFocus(null);
        return { status: "ok" };
    },
};

const selectionSetHoveredFeature: Operator<{ featureId: string | null }> = {
    id: "fangorn.selection.set_hovered_feature",
    label: "Set Hovered Feature",
    category: "selection",
    async execute(_ctx, params) {
        useSelectionStore.getState().setHoveredFeature(params.featureId);
        return { status: "ok" };
    },
    palette: false,
};

const selectionReorderDataset: Operator<{ fromIndex: number; toIndex: number }> = {
    id: "fangorn.selection.reorder_dataset",
    label: "Reorder Layer",
    category: "selection",
    description: "Change map layer stacking order",
    async execute(_ctx, params) {
        reorderTargetMapLayer(params.fromIndex, params.toIndex);
        return { status: "ok" };
    },
    palette: false,
};

const selectionSetLayerStyle: Operator<{ datasetId: string; style: string }> = {
    id: "fangorn.selection.set_layer_style",
    label: "Set Layer Style",
    category: "selection",
    description: "Change a dataset's map rendering style",
    async execute(_ctx, params) {
        setLayerStyleOnTargetMap(params.datasetId, params.style);
        return { status: "ok" };
    },
    palette: false,
};

const selectionAddToSelection: Operator<{ featureId: string }> = {
    id: "fangorn.selection.add_to_selection",
    label: "Add to Selection",
    category: "selection",
    async execute(_ctx, params) {
        useSelectionStore.getState().addToSelection(params.featureId);
        return { status: "ok" };
    },
    palette: false,
};

const selectionRemoveFromSelection: Operator<{ featureId: string }> = {
    id: "fangorn.selection.remove_from_selection",
    label: "Remove from Selection",
    category: "selection",
    async execute(_ctx, params) {
        useSelectionStore.getState().removeFromSelection(params.featureId);
        return { status: "ok" };
    },
    palette: false,
};

const selectionSetTemporalRange: Operator<{ range: [string, string] | null }> = {
    id: "fangorn.selection.set_temporal_range",
    label: "Set Temporal Range",
    category: "selection",
    async execute(_ctx, params) {
        useSelectionStore.getState().setTemporalRange(params.range);
        return { status: "ok" };
    },
    palette: false,
};

const selectionSetSpatialFilter: Operator<{ filter: Record<string, unknown> | null }> = {
    id: "fangorn.selection.set_spatial_filter",
    label: "Set Spatial Filter",
    category: "selection",
    async execute(_ctx, params) {
        useSelectionStore.getState().setSpatialFilter(params.filter);
        return { status: "ok" };
    },
    palette: false,
};

// Settings operators

const settingsSetModel: Operator<{ modelId: string | null }> = {
    id: "fangorn.settings.set_model",
    label: "Set Model",
    category: "settings",
    description: "Change the active LLM model",
    async execute(_ctx, params) {
        useSettingsStore.getState().setSelectedModel(params.modelId ?? "");
        return { status: "ok" };
    },
    // The choices are server data; the chat composer's pickers offer them.
    palette: false,
};

const settingsSetPersona: Operator<{ personaId: string | null }> = {
    id: "fangorn.settings.set_persona",
    label: "Set Persona",
    category: "settings",
    async execute(_ctx, params) {
        useSettingsStore.getState().setSelectedPersona(params.personaId);
        return { status: "ok" };
    },
    // The choices are server data; the chat composer's pickers offer them.
    palette: false,
};

const settingsSetPromptTemplate: Operator<{ templateId: string | null }> = {
    id: "fangorn.settings.set_prompt_template",
    label: "Set Prompt Template",
    category: "settings",
    async execute(_ctx, params) {
        useSettingsStore.getState().setSelectedPromptTemplate(params.templateId);
        return { status: "ok" };
    },
    // The choices are server data; the chat composer's pickers offer them.
    palette: false,
};

// Chat operators

const chatCreate: Operator<{ title?: string }> = {
    id: "fangorn.chat.create",
    label: "New Chat",
    category: "chat",
    description: "Start a new chat",
    // Not mod+n: browsers reserve Ctrl+N (new window) and never deliver it.
    shortcut: "mod+alt+n",
    async execute(ctx, params) {
        if (!ctx.workspace) {
            return { status: "error", message: "No active workspace" };
        }
        if (!params?.title) {
            // Open the draft chat, as the chat pane's "New" button does. The
            // first send creates the session titled from that message;
            // Entmoot never retitles an existing session, and creating one
            // here would leave an empty "New Chat" row per press.
            openChat(NEW_CHAT_ID);
            return { status: "ok" };
        }
        // A caller with a title (a script) gets the chat created now. Entmoot
        // takes its owner and workspace from the request.
        const chat: ChatSession = await ctx.client.entmoot.createChat({
            title: params.title,
        });
        useMessageStore.getState().addChat(chat);
        openChat(chat.chat_id);
        return { status: "ok", data: chat };
    },
    poll(ctx) {
        return ctx.workspace !== null;
    },
};

const chatSend: Operator<{ chatId: string; content: string; modelId?: string }> = {
    id: "fangorn.chat.send",
    label: "Send Message",
    category: "chat",
    description: "Send a message in a chat session",
    async execute(ctx, params) {
        const settings = useSettingsStore.getState();
        const modelId = params.modelId ?? settings.selectedModelId;
        if (!modelId) {
            return { status: "error", message: "No model selected" };
        }
        // The actual streaming is handled by the chat viewport's useChat hook.
        // This operator exists for scripting / macro recording.
        return { status: "ok", data: { chatId: params.chatId, content: params.content, modelId } };
    },
    // It sends nothing itself (the composer does), so the palette must not
    // offer it as if it did.
    palette: false,
};

// Dataset operators

const datasetDelete: Operator<{ datasetId: string }> = {
    id: "fangorn.dataset.delete",
    label: "Delete Dataset",
    category: "dataset",
    description: "Delete a dataset from the catalogue",
    async execute(ctx, params) {
        await ctx.client.xylem.deleteDataset(params.datasetId);
        return { status: "ok" };
    },
    // Destructive; the Explorer's delete confirms first.
    palette: false,
};

const datasetRefresh: Operator<{ datasetId: string }> = {
    id: "fangorn.dataset.refresh",
    label: "Refresh Dataset",
    category: "dataset",
    description: "Re-fetch dataset data from the server",
    async execute(ctx, params) {
        const data = await ctx.client.xylem.getWorkspaceObject(params.datasetId);
        return { status: "ok", data };
    },
    // Returns the object without updating any view, so nothing visible
    // would happen.
    palette: false,
};

export const coreOperators: Operator[] = [
    viewportSplit,
    viewportClose,
    viewportSetType,
    viewportMerge,
    viewportLoadPreset,
    viewportSetActive,
    viewportResize,
    selectionSet,
    selectionClear,
    selectionSetVisibleDatasets,
    selectionAddVisibleDataset,
    selectionRemoveVisibleDataset,
    selectionSetFocus,
    selectionClearFocus,
    selectionSetHoveredFeature,
    selectionReorderDataset,
    selectionSetLayerStyle,
    selectionAddToSelection,
    selectionRemoveFromSelection,
    selectionSetTemporalRange,
    selectionSetSpatialFilter,
    settingsSetModel,
    settingsSetPersona,
    settingsSetPromptTemplate,
    chatCreate,
    chatSend,
    datasetDelete,
    datasetRefresh,
];

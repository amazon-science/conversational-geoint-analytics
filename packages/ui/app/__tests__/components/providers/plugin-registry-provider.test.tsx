/**
 * Contract for components/providers/plugin-registry-provider.tsx
 *
 * Exports: <PluginRegistryProvider plugins?={PluginManifest[]}> which
 * initializes a PluginRegistry, activates the three core plugins
 * (operators, viewports, renderers) plus any extra plugins, and provides
 * the registry via PluginRegistryContext.
 *
 * Observable contract (from exports, types, and call sites):
 *  1. Children are rendered, and PluginRegistryContext provides a real
 *     PluginRegistry instance.
 *  2. Core plugins are activated: viewport types (chat, map, ...) are
 *     queryable, event renderers (content, ...) resolve, and core
 *     operators (fangorn.viewport.split, ...) are listed.
 *  3. Extra plugins from the `plugins` prop are activated exactly once —
 *     re-renders must NOT re-install/re-activate (ref-guarded), and the
 *     registry identity is stable across re-renders.
 *  4. A failing extra plugin does not break core plugin activation or
 *     rendering (activateAll collects failures).
 *  5. Each activated plugin receives a PluginContext whose state getters
 *     bridge LIVE app state:
 *       - state.workspace() -> workspace store activeWorkspace
 *       - state.selection() -> selection store fields (selectedFeatureIds,
 *         visibleDatasetIds, focus, hoveredFeatureId, temporalRange,
 *         temporalField, datasetLayerStyles, datasetOrder)
 *       - state.viewport() -> { layout, activeId } from viewport store
 *       - state.settings() -> { modelId, agentId } from settings store
 *       - state.datasets()/workspaceObjects() -> the active workspace's
 *         paged list in the react-query cache (["workspace-objects", wsId],
 *         an infinite query: items flattened across pages), [] when absent
 *       - state.objectCapabilities()/objectDimensions(id)/
 *         objectAnnotations(id) -> capability store
 *  6. ctx.ops.invoke(id, params) executes the operator with an
 *     OperatorContext built from live state: workspace, selection,
 *     workspaceObjects === datasets, spatialObjects/temporalObjects
 *     filtered by capability flags, activeViewport { id, type } resolved
 *     from the layout tree (recursing through split children; "unknown"
 *     when the id is not found; null when no viewport is active), and
 *     layout. Unknown operator ids resolve to an error result.
 *     ops.list(category?) and ops.get(id) delegate to the registry.
 *  7. ctx.on.operatorExecuted(handler) fires after every ops.invoke with
 *     (operatorId, params); the returned unsubscribe stops notifications.
 *     A throwing handler is logged: invoke still resolves with the
 *     operator's result and the remaining handlers still fire.
 *  8. ctx.on.event(type, handler) receives streaming events emitted on the
 *     streaming event bus; unsubscribe works.
 *  9. ctx.on.selectionChange / focusChange / visibilityChange /
 *     hoverChange / workspaceChange / capabilityChange fire ONLY when
 *     their specific slice of state changes (not on unrelated changes),
 *     with the new value.
 * 10. ctx.on.datasetChange fires when the active workspace's
 *     ["workspace-objects", wsId] cache entry updates, with its flattened
 *     items; other query keys (and other workspaces) don't fire.
 *
 * Boundary handling: FangornClient is a stub (network boundary). Zustand
 * stores, the react-query cache, the streaming event bus, and the plugin
 * runtime are all REAL.
 */

import React, { useContext } from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import "@testing-library/jest-dom";

// jose is an ESM crypto lib pulled in via lib/react-query -> lib/api/client
jest.mock("jose", () => ({
    EncryptJWT: jest.fn(),
    jwtDecrypt: jest.fn(),
}));
// Toast side effects from event renderers imported by the core renderers plugin
jest.mock("@/lib/services/notification-service", () => ({
    showResponseCompletedToast: jest.fn(),
}));

import { PluginRegistryProvider } from "@/components/providers/plugin-registry-provider";
import {
    PluginRegistry,
    PluginRegistryContext,
    type PluginManifest,
    type PluginContext,
    type Operator,
    type OperatorContext,
    type OperatorResult,
} from "@fangorn/plugins";
import { FangornContext } from "@fangorn/react";
import type { FangornClient, Workspace, WorkspaceObject, StreamingEvent } from "@fangorn/core";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useSettingsStore } from "@/lib/store/settings-slice";
import { queryClient as globalQueryClient } from "@/lib/react-query";
import { emitStreamingEvent } from "@/lib/store/message/streaming-event-bus";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const initialWorkspaceState = useWorkspaceStore.getState();
const initialSelectionState = useSelectionStore.getState();
const initialViewportState = useViewportStore.getState();
const initialSettingsState = useSettingsStore.getState();
const initialCapabilityState = useCapabilityStore.getState();

const fakeClient = { __fake: "fangorn-client" } as unknown as FangornClient;

let capturedRegistry: PluginRegistry | null = null;

function RegistryProbe() {
    capturedRegistry = useContext(PluginRegistryContext);
    return <div data-testid="probe-child">child content</div>;
}

/** Render the provider with an optional capture plugin; returns render utils. */
function renderProvider(extraPlugins?: PluginManifest[]) {
    return render(
        <FangornContext.Provider value={fakeClient}>
            <PluginRegistryProvider plugins={extraPlugins}>
                <RegistryProbe />
            </PluginRegistryProvider>
        </FangornContext.Provider>,
    );
}

/** Build a capture plugin that records its PluginContext on activation. */
function makeCapturePlugin(
    box: { ctx: PluginContext | null; activations: number },
    operators: Operator[] = [],
): PluginManifest {
    return {
        id: "test.capture",
        name: "Capture Plugin",
        version: "1.0.0",
        author: "test",
        contributions: { operators },
        activate(ctx: PluginContext) {
            box.ctx = ctx;
            box.activations += 1;
        },
    };
}

async function setupWithContext(operators: Operator[] = []) {
    const box: { ctx: PluginContext | null; activations: number } = {
        ctx: null,
        activations: 0,
    };
    const utils = renderProvider([makeCapturePlugin(box, operators)]);
    await waitFor(() => expect(box.ctx).not.toBeNull());
    return { box, ctx: box.ctx!, ...utils };
}

function makeWorkspace(id: string): Workspace {
    return { id, name: `ws-${id}` } as unknown as Workspace;
}

function makeObject(id: string): WorkspaceObject {
    return { id, title: `obj-${id}` } as unknown as WorkspaceObject;
}

const capsEntry = (over: Record<string, unknown> = {}) => ({
    isSpatial: false,
    isTemporal: false,
    isQueryable: false,
    isManaged: false,
    isStreaming: false,
    isProcessable: false,
    structure: null,
    dimensions: null,
    annotations: null,
    ...over,
});

/** Seed a workspace's object list in the shape useWorkspaceObjects caches. */
function seedObjectPages(workspaceId: string, pages: WorkspaceObject[][]) {
    globalQueryClient.setQueryData(["workspace-objects", workspaceId], {
        pages: pages.map((items) => ({ items, has_more: false })),
        pageParams: pages.map(() => undefined),
    });
}

beforeEach(() => {
    capturedRegistry = null;
    useWorkspaceStore.setState(initialWorkspaceState, true);
    useSelectionStore.setState(initialSelectionState, true);
    useViewportStore.setState(initialViewportState, true);
    useSettingsStore.setState(initialSettingsState, true);
    useCapabilityStore.setState(initialCapabilityState, true);
    globalQueryClient.clear();
});

// ---------------------------------------------------------------------------
// 1+2. Rendering, context provision, core plugin activation
// ---------------------------------------------------------------------------

describe("rendering and core plugin activation", () => {
    it("renders children and provides a PluginRegistry via context", async () => {
        renderProvider();
        expect(screen.getByTestId("probe-child")).toHaveTextContent("child content");
        expect(capturedRegistry).toBeInstanceOf(PluginRegistry);
    });

    it("activates the three core plugins", async () => {
        renderProvider();
        const registry = capturedRegistry!;
        await waitFor(() => {
            expect(registry.isActive("fangorn.core.operators")).toBe(true);
            expect(registry.isActive("fangorn.core.viewports")).toBe(true);
            expect(registry.isActive("fangorn.core.renderers")).toBe(true);
        });

        // Contributions are actually merged and queryable
        const viewportTypes = registry.getViewportTypes();
        expect(viewportTypes.has("chat")).toBe(true);
        expect(viewportTypes.has("map")).toBe(true);
        expect(registry.getEventRenderer("content")).not.toBeNull();
        const opIds = registry.operators.list().map((o) => o.id);
        expect(opIds).toContain("fangorn.viewport.split");
    });

    it("activates extra plugins exactly once, and keeps registry identity stable across re-renders", async () => {
        const box = { ctx: null as PluginContext | null, activations: 0 };
        const plugin = makeCapturePlugin(box);
        const { rerender } = render(
            <FangornContext.Provider value={fakeClient}>
                <PluginRegistryProvider plugins={[plugin]}>
                    <RegistryProbe />
                </PluginRegistryProvider>
            </FangornContext.Provider>,
        );
        await waitFor(() => expect(box.ctx).not.toBeNull());
        const firstRegistry = capturedRegistry;
        expect(firstRegistry!.isActive("test.capture")).toBe(true);

        rerender(
            <FangornContext.Provider value={fakeClient}>
                <PluginRegistryProvider plugins={[plugin]}>
                    <RegistryProbe />
                </PluginRegistryProvider>
            </FangornContext.Provider>,
        );
        // Flush any stray activation microtasks
        await act(async () => {});

        expect(capturedRegistry).toBe(firstRegistry);
        expect(box.activations).toBe(1);
    });

    it("a throwing extra plugin does not break core activation or rendering", async () => {
        const bad: PluginManifest = {
            id: "test.bad",
            name: "Bad Plugin",
            version: "1.0.0",
            author: "test",
            contributions: {},
            activate() {
                throw new Error("boom");
            },
        };
        renderProvider([bad]);
        expect(screen.getByTestId("probe-child")).toBeInTheDocument();
        const registry = capturedRegistry!;
        await waitFor(() => {
            expect(registry.isActive("fangorn.core.viewports")).toBe(true);
        });
        expect(registry.isActive("test.bad")).toBe(false);
    });
});

// ---------------------------------------------------------------------------
// 5. State getters bridge live store state
// ---------------------------------------------------------------------------

describe("PluginContext state getters", () => {
    it("workspace() reads the live workspace store", async () => {
        const { ctx } = await setupWithContext();
        expect(ctx.state.workspace()).toBeNull();

        const ws = makeWorkspace("ws-1");
        act(() => useWorkspaceStore.getState().setActiveWorkspace("ws-1", ws));
        expect(ctx.state.workspace()).toBe(ws);
    });

    it("selection() exposes selection fields plus target-map presentation (#492)", async () => {
        const { ctx } = await setupWithContext();
        act(() => {
            useSelectionStore.setState({
                selectedFeatureIds: ["f1", "f2"],
                focus: { kind: "dataset", datasetId: "d1" },
                hoveredFeatureId: "f2",
                temporalRange: ["2026-01-01", "2026-02-01"],
                temporalField: "ts",
            });
            // Map presentation now lives on the target map's layout node
            useViewportStore.getState().setLayout({
                type: "viewport",
                id: "map-1",
                viewport: "map",
            });
            useViewportStore.getState().addMapLayer("map-1", "d1", "heatmap");
        });
        expect(ctx.state.selection()).toEqual({
            selectedFeatureIds: ["f1", "f2"],
            visibleDatasetIds: ["d1"],
            focus: { kind: "dataset", datasetId: "d1" },
            hoveredFeatureId: "f2",
            temporalRange: ["2026-01-01", "2026-02-01"],
            temporalField: "ts",
            datasetLayerStyles: { d1: "heatmap" },
            datasetOrder: ["d1"],
        });
    });

    it("viewport() returns the live layout and active viewport id", async () => {
        const { ctx } = await setupWithContext();
        const layout = { type: "viewport", id: "vp-9", viewport: "map" } as const;
        act(() => {
            useViewportStore.getState().setLayout(layout);
            useViewportStore.getState().setActiveViewport("vp-9");
        });
        expect(ctx.state.viewport()).toEqual({ layout, activeId: "vp-9" });
    });

    it("settings() returns modelId and taskHandler from the settings store", async () => {
        const { ctx } = await setupWithContext();
        act(() => {
            useSettingsStore.setState({
                selectedModelId: "model-x",
                selectedAgentId: "agent-y",
            });
        });
        expect(ctx.state.settings()).toEqual(
            expect.objectContaining({ modelId: "model-x" }),
        );
        expect(
            (ctx.state.settings() as unknown as { taskHandler: string }).taskHandler,
        ).toBe("agent-y");
    });

    it("datasets() and workspaceObjects() read the react-query cache, [] when absent", async () => {
        const { ctx } = await setupWithContext();
        act(() =>
            useWorkspaceStore
                .getState()
                .setActiveWorkspace("ws-1", makeWorkspace("ws-1")),
        );
        expect(ctx.state.datasets()).toEqual([]);
        expect(ctx.state.workspaceObjects()).toEqual([]);

        const [a, b, c] = [makeObject("a"), makeObject("b"), makeObject("c")];
        // The shape useWorkspaceObjects' infinite query writes.
        seedObjectPages("ws-1", [[a, b], [c]]);
        // Another workspace's list is not the active one's.
        seedObjectPages("ws-other", [[makeObject("zz")]]);
        expect(ctx.state.workspaceObjects()).toEqual([a, b, c]);
        expect(ctx.state.datasets()).toEqual([a, b, c]);
    });

    it("objectCapabilities / objectDimensions / objectAnnotations read the capability store", async () => {
        const { ctx } = await setupWithContext();
        const dims = { spatial: { extent: [0, 0, 1, 1] } };
        const anns = [{ key: "k", value: "v" }];
        const caps = {
            a: capsEntry({ isSpatial: true, dimensions: dims, annotations: anns }),
        };
        act(() => {
            useCapabilityStore.setState({
                capabilities: caps as never,
            });
        });
        expect(ctx.state.objectCapabilities()).toEqual(caps);
        expect(ctx.state.objectDimensions("a")).toEqual(dims);
        expect(ctx.state.objectAnnotations("a")).toEqual(anns);
        // missing id falls through to null
        expect(ctx.state.objectDimensions("missing")).toBeNull();
        expect(ctx.state.objectAnnotations("missing")).toBeNull();
    });
});

// ---------------------------------------------------------------------------
// 6+7. ops.invoke builds an OperatorContext from live state
// ---------------------------------------------------------------------------

describe("ops bridge", () => {
    function makeCapturingOperator(seen: { ctx: OperatorContext | null }): Operator {
        return {
            id: "test.op.capture",
            label: "Capture Ctx",
            category: "test",
            async execute(octx): Promise<OperatorResult> {
                seen.ctx = octx;
                return { status: "ok", data: 42 };
            },
        };
    }

    it("invoke() executes the operator with an OperatorContext built from live state", async () => {
        const seen = { ctx: null as OperatorContext | null };
        const { ctx } = await setupWithContext([makeCapturingOperator(seen)]);

        // Seed state: workspace, objects, capabilities, nested layout
        const ws = makeWorkspace("ws-2");
        act(() => useWorkspaceStore.getState().setActiveWorkspace("ws-2", ws));

        const items = [makeObject("sp"), makeObject("tm"), makeObject("plain")];
        seedObjectPages("ws-2", [items]);
        act(() => {
            useCapabilityStore.setState({
                capabilities: {
                    sp: capsEntry({ isSpatial: true }),
                    tm: capsEntry({ isTemporal: true }),
                } as never,
            });
            useViewportStore.getState().setLayout({
                type: "split",
                id: "root",
                direction: "horizontal",
                children: [
                    { type: "viewport", id: "vp-a", viewport: "map" },
                    { type: "viewport", id: "vp-b", viewport: "timeline" },
                ],
            } as never);
            useViewportStore.getState().setActiveViewport("vp-b");
            useSelectionStore.getState().setSelection(["f9"]);
        });

        const result = await ctx.ops.invoke("test.op.capture", { p: 1 });
        expect(result).toEqual({ status: "ok", data: 42 });

        const octx = seen.ctx!;
        expect(octx.client).toBe(fakeClient);
        expect(octx.workspace).toBe(ws);
        expect(octx.selection.selectedFeatureIds).toEqual(["f9"]);
        expect(octx.workspaceObjects).toEqual(items);
        expect(octx.datasets).toEqual(items);
        expect(octx.spatialObjects.map((o) => o.id)).toEqual(["sp"]);
        expect(octx.temporalObjects.map((o) => o.id)).toEqual(["tm"]);
        // Recursed through the split tree to resolve the viewport type
        expect(octx.activeViewport).toEqual({ id: "vp-b", type: "timeline" });
        expect(octx.layout).toEqual(
            expect.objectContaining({ type: "split", id: "root" }),
        );
    });

    it("activeViewport is null with no active viewport, and type 'unknown' when the id is not in the layout", async () => {
        const seen = { ctx: null as OperatorContext | null };
        const { ctx } = await setupWithContext([makeCapturingOperator(seen)]);

        act(() => useViewportStore.getState().setActiveViewport(null));
        await ctx.ops.invoke("test.op.capture");
        expect(seen.ctx!.activeViewport).toBeNull();

        act(() => useViewportStore.getState().setActiveViewport("no-such-vp"));
        await ctx.ops.invoke("test.op.capture");
        expect(seen.ctx!.activeViewport).toEqual({
            id: "no-such-vp",
            type: "unknown",
        });
    });

    it("invoke() of an unknown operator returns an error result", async () => {
        const { ctx } = await setupWithContext();
        const result = await ctx.ops.invoke("does.not.exist");
        expect(result.status).toBe("error");
        expect((result as { message: string }).message).toMatch(/not found/i);
    });

    it("list() and get() delegate to the operator registry", async () => {
        const seen = { ctx: null as OperatorContext | null };
        const op = makeCapturingOperator(seen);
        const { ctx } = await setupWithContext([op]);

        expect(ctx.ops.get("test.op.capture")?.label).toBe("Capture Ctx");
        expect(ctx.ops.get("nope")).toBeUndefined();
        expect(ctx.ops.list("test").map((o) => o.id)).toEqual(["test.op.capture"]);
        // Unfiltered list includes core operators too
        expect(ctx.ops.list().length).toBeGreaterThan(1);
    });

    it("a throwing operatorExecuted listener neither rejects invoke nor skips the others", async () => {
        const seen = { ctx: null as OperatorContext | null };
        const { ctx } = await setupWithContext([makeCapturingOperator(seen)]);
        const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
        const calls: string[] = [];
        const unsubBad = ctx.on.operatorExecuted(() => {
            throw new Error("listener blew up");
        });
        const unsubGood = ctx.on.operatorExecuted((id) => calls.push(id));

        try {
            await expect(
                ctx.ops.invoke("test.op.capture", { n: 1 }),
            ).resolves.toEqual({ status: "ok", data: 42 });
            expect(calls).toEqual(["test.op.capture"]);
            expect(errorSpy).toHaveBeenCalledWith(
                "Operator-executed listener error:",
                expect.any(Error),
            );
        } finally {
            unsubBad();
            unsubGood();
            errorSpy.mockRestore();
        }
    });

    it("operatorExecuted listeners fire with (id, params) after invoke; unsubscribe stops them", async () => {
        const seen = { ctx: null as OperatorContext | null };
        const { ctx } = await setupWithContext([makeCapturingOperator(seen)]);

        const calls: Array<[string, unknown]> = [];
        const unsub = ctx.on.operatorExecuted((id, params) => calls.push([id, params]));

        await ctx.ops.invoke("test.op.capture", { n: 7 });
        expect(calls).toEqual([["test.op.capture", { n: 7 }]]);

        unsub();
        await ctx.ops.invoke("test.op.capture", { n: 8 });
        expect(calls).toEqual([["test.op.capture", { n: 7 }]]);
    });
});

// ---------------------------------------------------------------------------
// 8-10. Event subscriptions
// ---------------------------------------------------------------------------

describe("PluginContext event subscriptions", () => {
    it("on.event() receives streaming events from the bus; unsubscribe works", async () => {
        const { ctx } = await setupWithContext();
        const received: unknown[] = [];
        const unsub = ctx.on.event("content", (e) => received.push(e));

        const event = { type: "content", content: "hi" } as unknown as StreamingEvent;
        emitStreamingEvent(event);
        expect(received).toEqual([event]);

        // Other types are not delivered to this subscription
        emitStreamingEvent({ type: "status" } as unknown as StreamingEvent);
        expect(received).toHaveLength(1);

        unsub();
        emitStreamingEvent(event);
        expect(received).toHaveLength(1);
    });

    it("selectionChange fires only when selectedFeatureIds changes", async () => {
        const { ctx } = await setupWithContext();
        const calls: string[][] = [];
        const unsub = ctx.on.selectionChange((ids) => calls.push(ids));

        // Unrelated change: no fire
        act(() => useSelectionStore.getState().setHoveredFeature("h1"));
        expect(calls).toEqual([]);

        act(() => useSelectionStore.getState().setSelection(["f1", "f2"]));
        expect(calls).toEqual([["f1", "f2"]]);
        unsub();
        act(() => useSelectionStore.getState().setSelection(["f3"]));
        expect(calls).toEqual([["f1", "f2"]]);
    });

    it("focusChange fires only when focus changes", async () => {
        const { ctx } = await setupWithContext();
        const calls: unknown[] = [];
        ctx.on.focusChange((f) => calls.push(f));

        act(() => useSelectionStore.getState().setSelection(["fx"]));
        expect(calls).toEqual([]);

        const focus = { kind: "dataset", datasetId: "d7" } as const;
        act(() => useSelectionStore.getState().setFocus(focus));
        expect(calls).toEqual([focus]);
    });

    it("visibilityChange fires only when the target map's dataset set changes (#492)", async () => {
        const { ctx } = await setupWithContext();
        act(() => {
            useViewportStore.getState().setLayout({
                type: "viewport",
                id: "map-1",
                viewport: "map",
            });
        });
        const calls: string[][] = [];
        ctx.on.visibilityChange((ids) => calls.push(ids));

        act(() => useSelectionStore.getState().setHoveredFeature("h2"));
        expect(calls).toEqual([]);

        act(() => {
            useViewportStore.getState().addMapLayer("map-1", "d1");
            useViewportStore.getState().addMapLayer("map-1", "d2");
        });
        expect(calls).toEqual([["d1"], ["d1", "d2"]]);

        // Camera-only changes touch the layout but not visibility — no event
        act(() =>
            useViewportStore
                .getState()
                .setMapCamera("map-1", { longitude: 1, latitude: 2, zoom: 3 }),
        );
        expect(calls).toEqual([["d1"], ["d1", "d2"]]);
    });

    it("hoverChange fires only when hoveredFeatureId changes", async () => {
        const { ctx } = await setupWithContext();
        const calls: Array<string | null> = [];
        ctx.on.hoverChange((id) => calls.push(id));

        act(() => useSelectionStore.getState().setSelection(["s1"]));
        expect(calls).toEqual([]);

        act(() => useSelectionStore.getState().setHoveredFeature("f42"));
        expect(calls).toEqual(["f42"]);
        act(() => useSelectionStore.getState().setHoveredFeature(null));
        expect(calls).toEqual(["f42", null]);
    });

    it("workspaceChange fires only when activeWorkspace changes", async () => {
        const { ctx } = await setupWithContext();
        const calls: unknown[] = [];
        ctx.on.workspaceChange((ws) => calls.push(ws));

        const ws = makeWorkspace("ws-3");
        act(() => useWorkspaceStore.getState().setActiveWorkspace("ws-3", ws));
        expect(calls).toEqual([ws]);

        // Same reference set again → no change → no fire
        act(() =>
            useWorkspaceStore.setState({ activeWorkspaceId: "renamed" }),
        );
        expect(calls).toEqual([ws]);
    });

    it("capabilityChange fires only when the capabilities map changes", async () => {
        const { ctx } = await setupWithContext();
        const calls: unknown[] = [];
        ctx.on.capabilityChange((caps) => calls.push(caps));

        // Store update that keeps the same capabilities reference: no fire
        act(() =>
            useCapabilityStore.setState({
                capabilities: useCapabilityStore.getState().capabilities,
            }),
        );
        expect(calls).toEqual([]);

        const caps = { x: capsEntry({ isSpatial: true }) };
        act(() =>
            useCapabilityStore.setState({ capabilities: caps as never }),
        );
        expect(calls).toEqual([caps]);
    });

    it("datasetChange fires when the workspace-objects query cache updates", async () => {
        const { ctx } = await setupWithContext();
        const calls: WorkspaceObject[][] = [];
        act(() =>
            useWorkspaceStore
                .getState()
                .setActiveWorkspace("ws-1", makeWorkspace("ws-1")),
        );
        const unsub = ctx.on.datasetChange((objs) => calls.push(objs));

        const items = [makeObject("q1"), makeObject("q2")];
        seedObjectPages("ws-1", [[items[0]], [items[1]]]);
        expect(calls.length).toBeGreaterThanOrEqual(1);
        expect(calls[calls.length - 1]).toEqual(items);

        // Other query keys and other workspaces do not trigger the handler
        const before = calls.length;
        globalQueryClient.setQueryData(["something-else"], { items: [makeObject("zz")] });
        seedObjectPages("ws-other", [[makeObject("zz")]]);
        expect(calls.length).toBe(before);

        unsub();
    });
});

/**
 * PluginRegistry — contribution queries, priority resolution, and
 * notification robustness.
 *
 * Complements registry.test.ts (lifecycle basics) by exercising the
 * query surface: getEventRenderer, getPanels, getMenuItems, getKeymap,
 * plus listener error isolation and non-Error failure normalization.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { PluginRegistry } from "../src/registry.js";
import { OperatorRegistry } from "../src/operator.js";
import type { PluginManifest } from "../src/manifest.js";

function makeManifest(
    overrides: Partial<PluginManifest> = {},
): PluginManifest {
    return {
        id: "test-plugin",
        name: "Test Plugin",
        version: "1.0.0",
        contributions: {},
        activate: vi.fn(),
        ...overrides,
    };
}

function makeDeps() {
    return {
        getState: {
            workspace: () => null,
            selection: () => ({
                selectedFeatureIds: [],
                visibleDatasetIds: [],
                focus: null,
                hoveredFeatureId: null,
                temporalRange: null,
                temporalField: null,
                datasetLayerStyles: {},
                datasetOrder: [],
            }),
            viewport: () => ({
                layout: {
                    type: "viewport" as const,
                    id: "v1",
                    viewport: "chat" as const,
                },
                activeId: null,
            }),
            settings: () => ({ modelId: null, taskHandler: "simple" }),
            datasets: () => [],
        },
        ops: {
            invoke: vi.fn(),
            list: vi.fn().mockReturnValue([]),
            get: vi.fn(),
        },
        on: {
            event: vi.fn().mockReturnValue(() => {}),
            selectionChange: vi.fn().mockReturnValue(() => {}),
            focusChange: vi.fn().mockReturnValue(() => {}),
            visibilityChange: vi.fn().mockReturnValue(() => {}),
            hoverChange: vi.fn().mockReturnValue(() => {}),
            datasetChange: vi.fn().mockReturnValue(() => {}),
            workspaceChange: vi.fn().mockReturnValue(() => {}),
            operatorExecuted: vi.fn().mockReturnValue(() => {}),
        },
    };
}

function createRegistry(operators?: OperatorRegistry) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return new PluginRegistry({} as any, makeDeps() as any, operators);
}

const renderer = (name: string) => {
    const component = () => null;
    Object.defineProperty(component, "name", { value: name });
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return component as any;
};

describe("PluginRegistry queries", () => {
    let registry: PluginRegistry;

    beforeEach(() => {
        registry = createRegistry();
        vi.spyOn(console, "warn").mockImplementation(() => {});
        vi.spyOn(console, "error").mockImplementation(() => {});
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    describe("constructor operator registry", () => {
        // Contract: a caller-supplied OperatorRegistry is used as-is so
        // plugins share one operator namespace with the host app;
        // otherwise a fresh registry is created.
        it("uses the provided operator registry instance", () => {
            const shared = new OperatorRegistry();
            const r = createRegistry(shared);
            expect(r.operators).toBe(shared);
        });

        it("creates its own operator registry when none provided", () => {
            expect(registry.operators).toBeInstanceOf(OperatorRegistry);
        });
    });

    describe("getEventRenderer", () => {
        // Contract: after activating a plugin contributing an event
        // renderer for type T, getEventRenderer(T) returns that
        // component; unknown types return null. When multiple plugins
        // contribute for the same type, the highest priority wins
        // (default priority 0; equal priority = later registration wins).
        it("returns the contributed component for its event type", async () => {
            const comp = renderer("ContentRenderer");
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: {
                        eventRenderers: [{ eventType: "content", component: comp }],
                    },
                }),
            );
            await registry.activate("p1");
            expect(registry.getEventRenderer("content")).toBe(comp);
        });

        it("returns null for an event type nobody contributed", () => {
            expect(registry.getEventRenderer("nope")).toBeNull();
        });

        it("higher priority renderer overrides lower priority one", async () => {
            const low = renderer("Low");
            const high = renderer("High");
            await registry.install(
                makeManifest({
                    id: "low",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: low, priority: 1 },
                        ],
                    },
                }),
            );
            await registry.activate("low");
            await registry.install(
                makeManifest({
                    id: "high",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: high, priority: 5 },
                        ],
                    },
                }),
            );
            await registry.activate("high");
            expect(registry.getEventRenderer("content")).toBe(high);
        });

        it("lower priority renderer does NOT override existing higher one", async () => {
            const high = renderer("High");
            const low = renderer("Low");
            await registry.install(
                makeManifest({
                    id: "high",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: high, priority: 5 },
                        ],
                    },
                }),
            );
            await registry.activate("high");
            await registry.install(
                makeManifest({
                    id: "low",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: low, priority: 1 },
                        ],
                    },
                }),
            );
            await registry.activate("low");
            expect(registry.getEventRenderer("content")).toBe(high);
        });

        it("deactivating the losing plugin keeps the winner registered", async () => {
            // The winner owns the slot; unregistering another plugin's
            // contribution for the same event type must not clear it.
            const high = renderer("High");
            await registry.install(
                makeManifest({
                    id: "high",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: high, priority: 5 },
                        ],
                    },
                }),
            );
            await registry.activate("high");
            await registry.install(
                makeManifest({
                    id: "low",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: renderer("Low"), priority: 1 },
                        ],
                    },
                }),
            );
            await registry.activate("low");
            await registry.deactivate("low");
            expect(registry.getEventRenderer("content")).toBe(high);
        });

        it("deactivating the owning plugin removes its renderer", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: {
                        eventRenderers: [
                            { eventType: "content", component: renderer("R") },
                        ],
                    },
                }),
            );
            await registry.activate("p1");
            await registry.deactivate("p1");
            expect(registry.getEventRenderer("content")).toBeNull();
        });
    });

    describe("getPanels", () => {
        // Contract: getPanels(placement) returns only panels for that
        // placement, tagged with the contributing pluginId, sorted
        // ascending by `order` (missing order defaults to 100).
        const panel = (id: string, placement: string, order?: number) =>
            ({
                id,
                label: id,
                placement,
                component: renderer(id),
                ...(order !== undefined ? { order } : {}),
                // eslint-disable-next-line @typescript-eslint/no-explicit-any
            }) as any;

        it("filters by placement and sorts by order with default 100", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: {
                        panels: [
                            panel("late", "sidebar", 200),
                            panel("default-order", "sidebar"),
                            panel("early", "sidebar", 1),
                            panel("elsewhere", "toolbar", 0),
                        ],
                    },
                }),
            );
            await registry.activate("p1");

            const sidebar = registry.getPanels("sidebar");
            expect(sidebar.map((p) => p.id)).toEqual([
                "early",
                "default-order",
                "late",
            ]);
            expect(sidebar.every((p) => p.pluginId === "p1")).toBe(true);
            expect(registry.getPanels("toolbar").map((p) => p.id)).toEqual([
                "elsewhere",
            ]);
            expect(registry.getPanels("properties")).toEqual([]);
        });

        it("removes a plugin's panels on deactivate, keeping others", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: { panels: [panel("a", "sidebar")] },
                }),
            );
            await registry.install(
                makeManifest({
                    id: "p2",
                    contributions: { panels: [panel("b", "sidebar")] },
                }),
            );
            await registry.activate("p1");
            await registry.activate("p2");
            await registry.deactivate("p1");
            expect(registry.getPanels("sidebar").map((p) => p.id)).toEqual(["b"]);
        });
    });

    describe("getMenuItems", () => {
        // Contract: getMenuItems(parent) returns items for that parent
        // menu, tagged with pluginId, sorted ascending by order
        // (default 100).
        const menu = (id: string, parent: string, order?: number) =>
            ({
                id,
                label: id,
                parent,
                operator: `op.${id}`,
                ...(order !== undefined ? { order } : {}),
                // eslint-disable-next-line @typescript-eslint/no-explicit-any
            }) as any;

        it("filters by parent and sorts by order with default 100", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: {
                        menus: [
                            menu("no-order", "viewport.context"),
                            menu("first", "viewport.context", 10),
                            menu("other-menu", "header.file", 1),
                        ],
                    },
                }),
            );
            await registry.activate("p1");

            const items = registry.getMenuItems("viewport.context");
            expect(items.map((m) => m.id)).toEqual(["first", "no-order"]);
            expect(items[0].pluginId).toBe("p1");
            expect(
                registry.getMenuItems("header.file").map((m) => m.id),
            ).toEqual(["other-menu"]);
        });

        it("removes menu items on deactivate", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: { menus: [menu("m1", "viewport.context")] },
                }),
            );
            await registry.activate("p1");
            await registry.deactivate("p1");
            expect(registry.getMenuItems("viewport.context")).toEqual([]);
        });
    });

    describe("getKeymap", () => {
        // Contract: getKeymap returns ALL registered shortcuts tagged
        // with pluginId, as a defensive copy — mutating the returned
        // array must not affect the registry.
        it("returns all keymaps with pluginId as a defensive copy", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: {
                        keymap: [
                            { id: "k1", key: "mod+k", operator: "op.k" },
                        ],
                    },
                }),
            );
            await registry.activate("p1");

            const keymap = registry.getKeymap();
            expect(keymap).toHaveLength(1);
            expect(keymap[0]).toMatchObject({
                id: "k1",
                key: "mod+k",
                operator: "op.k",
                pluginId: "p1",
            });

            keymap.pop();
            expect(registry.getKeymap()).toHaveLength(1);
        });

        it("removes keymaps on deactivate", async () => {
            await registry.install(
                makeManifest({
                    id: "p1",
                    contributions: {
                        keymap: [{ id: "k1", key: "mod+k", operator: "op.k" }],
                    },
                }),
            );
            await registry.activate("p1");
            await registry.deactivate("p1");
            expect(registry.getKeymap()).toEqual([]);
        });
    });

    describe("snapshot stability", () => {
        // Contract: listPlugins/getViewportTypes return referentially
        // stable snapshots between mutations (useSyncExternalStore
        // requirement) and new references after a mutation.
        it("returns the same references until the registry changes", async () => {
            await registry.install(makeManifest({ id: "p1" }));
            const list1 = registry.listPlugins();
            const vp1 = registry.getViewportTypes();
            expect(registry.listPlugins()).toBe(list1);
            expect(registry.getViewportTypes()).toBe(vp1);

            await registry.install(makeManifest({ id: "p2" }));
            expect(registry.listPlugins()).not.toBe(list1);
            expect(registry.listPlugins().map((m) => m.id)).toEqual([
                "p1",
                "p2",
            ]);
        });
    });

    describe("notification robustness", () => {
        // Contract: a throwing listener must not prevent other
        // listeners from being notified nor break the mutation itself.
        it("isolates listener errors and still notifies later listeners", async () => {
            const bad = vi.fn(() => {
                throw new Error("listener boom");
            });
            let goodCalls = 0;
            registry.subscribe(bad);
            registry.subscribe(() => {
                goodCalls += 1;
            });

            await registry.install(makeManifest({ id: "p1" }));

            expect(goodCalls).toBe(1);
            expect(registry.getPlugin("p1")).toBeDefined();
        });
    });

    describe("activateAll failure normalization", () => {
        // Contract: non-Error rejection values are wrapped in an Error
        // whose message is String(err).
        it("wraps non-Error activation failures in an Error", async () => {
            const result = await registry.activateAll([
                makeManifest({
                    id: "weird",
                    activate: vi.fn().mockRejectedValue("string failure"),
                }),
            ]);
            expect(result.failed).toHaveLength(1);
            expect(result.failed[0].error).toBeInstanceOf(Error);
            expect(result.failed[0].error.message).toBe("string failure");
        });
    });

    describe("idempotent lifecycle edges", () => {
        // Contract: activating an already-active plugin is a no-op
        // (activate() not called twice); deactivating a non-active or
        // unknown plugin is a silent no-op; uninstalling an unknown
        // plugin is a silent no-op.
        it("activate is a no-op when already active", async () => {
            const activate = vi.fn();
            await registry.install(makeManifest({ id: "p1", activate }));
            await registry.activate("p1");
            await registry.activate("p1");
            expect(activate).toHaveBeenCalledTimes(1);
        });

        it("deactivate/uninstall of unknown plugins do not throw", async () => {
            await expect(registry.deactivate("ghost")).resolves.toBeUndefined();
            await expect(registry.uninstall("ghost")).resolves.toBeUndefined();
        });

        it("deactivate of an installed-but-inactive plugin is a no-op", async () => {
            const deactivate = vi.fn();
            await registry.install(makeManifest({ id: "p1", deactivate }));
            await registry.deactivate("p1");
            expect(deactivate).not.toHaveBeenCalled();
            expect(registry.getPlugin("p1")).toBeDefined();
        });

        it("a scope with nothing registered offers nothing, not the default", () => {
            // Load-bearing for the platform-admin pane: falling back to the
            // workspace snapshot on an empty scope would drop chat and the data
            // explorer into the admin surface the moment the registry failed to
            // load, which is exactly the leak scoping exists to prevent.
            const empty = registry.getViewportTypes("platform");
            expect(empty.size).toBe(0);
            // And it must stay referentially stable, since useSyncExternalStore
            // re-renders forever on a fresh object each call.
            expect(registry.getViewportTypes("platform")).toBe(empty);
        });
    });
});

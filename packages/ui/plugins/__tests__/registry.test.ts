import { describe, it, expect, vi, beforeEach } from "vitest";
import { PluginRegistry } from "../src/registry.js";
import type { PluginManifest } from "../src/manifest.js";
import type { PluginContext } from "../src/context.js";

function makeManifest(overrides: Partial<PluginManifest> = {}): PluginManifest {
    return {
        id: "test-plugin",
        name: "Test Plugin",
        version: "1.0.0",
        contributions: {},
        activate: vi.fn(),
        ...overrides,
    };
}

function createRegistry() {
    const client = {} as any;
    const deps = {
        getState: {
            workspace: () => null,
            selection: () => ({ selectedFeatureIds: [], visibleDatasetIds: [], focus: null, hoveredFeatureId: null, temporalRange: null, temporalField: null, datasetLayerStyles: {}, datasetOrder: [] }),
            viewport: () => ({ layout: { type: "viewport" as const, id: "v1", viewport: "chat" as const }, activeId: null }),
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
    return new PluginRegistry(client, deps);
}

describe("PluginRegistry", () => {
    let registry: PluginRegistry;

    beforeEach(() => {
        registry = createRegistry();
    });

    describe("ops", () => {
        it("is the host's ops, the same one plugins receive", async () => {
            let pluginOps: PluginContext["ops"] | undefined;
            await registry.install(
                makeManifest({
                    id: "p1",
                    activate: (ctx: PluginContext) => {
                        pluginOps = ctx.ops;
                    },
                }),
            );
            await registry.activate("p1");
            expect(pluginOps).toBeDefined();
            expect(registry.ops).toBe(pluginOps);
        });
    });

    describe("install / uninstall lifecycle", () => {
        it("installs a plugin", async () => {
            const manifest = makeManifest({ id: "p1" });
            await registry.install(manifest);
            expect(registry.getPlugin("p1")).toBe(manifest);
            expect(registry.listPlugins()).toHaveLength(1);
        });

        it("replaces existing plugin on re-install", async () => {
            const m1 = makeManifest({ id: "p1", name: "V1" });
            const m2 = makeManifest({ id: "p1", name: "V2" });
            await registry.install(m1);
            await registry.install(m2);
            expect(registry.getPlugin("p1")?.name).toBe("V2");
            expect(registry.listPlugins()).toHaveLength(1);
        });

        it("uninstall removes plugin", async () => {
            await registry.install(makeManifest({ id: "p1" }));
            await registry.uninstall("p1");
            expect(registry.getPlugin("p1")).toBeUndefined();
            expect(registry.listPlugins()).toHaveLength(0);
        });

        it("uninstall deactivates if active", async () => {
            const deactivate = vi.fn();
            const manifest = makeManifest({ id: "p1", deactivate });
            await registry.install(manifest);
            await registry.activate("p1");
            await registry.uninstall("p1");
            expect(deactivate).toHaveBeenCalled();
        });
    });

    describe("activate / deactivate", () => {
        it("activate sets status to active", async () => {
            await registry.install(makeManifest({ id: "p1" }));
            await registry.activate("p1");
            expect(registry.isActive("p1")).toBe(true);
        });

        it("activate calls manifest.activate with context", async () => {
            const activate = vi.fn();
            await registry.install(makeManifest({ id: "p1", activate }));
            await registry.activate("p1");
            expect(activate).toHaveBeenCalledOnce();
            expect(activate.mock.calls[0][0]).toHaveProperty("pluginId", "p1");
        });

        it("activate throws for non-existent plugin", async () => {
            await expect(registry.activate("missing")).rejects.toThrow("Plugin not found");
        });

        it("activate throws when dependency is not active", async () => {
            await registry.install(makeManifest({ id: "dep" }));
            await registry.install(makeManifest({ id: "p1", dependencies: ["dep"] }));
            // dep is installed but not activated
            await expect(registry.activate("p1")).rejects.toThrow("requires dep to be active");
        });

        it("activate works when dependency is active", async () => {
            await registry.install(makeManifest({ id: "dep" }));
            await registry.activate("dep");
            await registry.install(makeManifest({ id: "p1", dependencies: ["dep"] }));
            await registry.activate("p1");
            expect(registry.isActive("p1")).toBe(true);
        });

        it("activate rolls back contributions on error", async () => {
            const op = { id: "op.1", label: "Op", category: "test", execute: vi.fn() };
            const manifest = makeManifest({
                id: "p1",
                contributions: { operators: [op as any] },
                activate: vi.fn().mockRejectedValue(new Error("activate failed")),
            });
            await registry.install(manifest);
            await expect(registry.activate("p1")).rejects.toThrow("activate failed");
            // Operator should have been rolled back
            expect(registry.operators.get("op.1")).toBeUndefined();
        });

        it("deactivate calls manifest.deactivate", async () => {
            const deactivate = vi.fn();
            await registry.install(makeManifest({ id: "p1", deactivate }));
            await registry.activate("p1");
            await registry.deactivate("p1");
            expect(deactivate).toHaveBeenCalled();
            expect(registry.isActive("p1")).toBe(false);
        });
    });

    describe("activateAll", () => {
        it("activates in topological dependency order", async () => {
            const order: string[] = [];
            const makeTracked = (id: string, deps?: string[]) =>
                makeManifest({
                    id,
                    dependencies: deps,
                    activate: vi.fn().mockImplementation(() => { order.push(id); }),
                });

            const result = await registry.activateAll([
                makeTracked("c", ["b"]),
                makeTracked("a"),
                makeTracked("b", ["a"]),
            ]);

            expect(result.failed).toHaveLength(0);
            expect(order).toEqual(["a", "b", "c"]);
        });

        it("detects circular dependencies", async () => {
            const manifests = [
                makeManifest({ id: "a", dependencies: ["b"] }),
                makeManifest({ id: "b", dependencies: ["a"] }),
            ];
            await expect(registry.activateAll(manifests)).rejects.toThrow(
                "Circular plugin dependency",
            );
        });

        it("collects failures without stopping", async () => {
            const manifests = [
                makeManifest({ id: "ok" }),
                makeManifest({
                    id: "broken",
                    activate: vi.fn().mockRejectedValue(new Error("fail")),
                }),
            ];
            const result = await registry.activateAll(manifests);
            expect(result.failed).toHaveLength(1);
            expect(result.failed[0].id).toBe("broken");
            expect(registry.isActive("ok")).toBe(true);
        });
    });

    describe("contributions", () => {
        it("registers and queries viewport contributions", async () => {
            const viewport = { type: "custom-map", label: "Custom Map", component: {} as any };
            await registry.install(makeManifest({
                id: "p1",
                contributions: { viewports: [viewport as any] },
            }));
            await registry.activate("p1");
            expect(registry.getViewportTypes().has("custom-map")).toBe(true);
        });

        it("unregisters viewport contributions on deactivate", async () => {
            const viewport = { type: "custom-map", label: "Custom Map", component: {} as any };
            await registry.install(makeManifest({
                id: "p1",
                contributions: { viewports: [viewport as any] },
            }));
            await registry.activate("p1");
            await registry.deactivate("p1");
            expect(registry.getViewportTypes().has("custom-map")).toBe(false);
        });

        it("registers operators via the operator registry", async () => {
            const op = { id: "op.1", label: "Op", category: "test", execute: vi.fn() };
            await registry.install(makeManifest({
                id: "p1",
                contributions: { operators: [op as any] },
            }));
            await registry.activate("p1");
            expect(registry.operators.get("op.1")).toBeDefined();
        });
    });

    describe("subscribe", () => {
        it("fires listener on install", async () => {
            const listener = vi.fn();
            registry.subscribe(listener);
            await registry.install(makeManifest({ id: "p1" }));
            expect(listener).toHaveBeenCalled();
        });

        it("unsubscribe stops notifications", async () => {
            const listener = vi.fn();
            const unsub = registry.subscribe(listener);
            unsub();
            await registry.install(makeManifest({ id: "p1" }));
            expect(listener).not.toHaveBeenCalled();
        });
    });
});

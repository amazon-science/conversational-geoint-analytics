import { describe, it, expect, vi, beforeEach } from "vitest";

// Use a minimal jsdom-like localStorage mock for Node environment
const storageMap = new Map<string, string>();
const mockLocalStorage = {
    getItem: vi.fn((key: string) => storageMap.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => { storageMap.set(key, value); }),
    removeItem: vi.fn((key: string) => { storageMap.delete(key); }),
};
vi.stubGlobal("localStorage", mockLocalStorage);

import { createPluginContext } from "../src/context.js";

describe("createPluginContext", () => {
    const client = {} as any;
    const deps = {
        getState: {
            workspace: () => null,
            selection: () => ({ selectedFeatureIds: [], visibleDatasetIds: [], focus: null, hoveredFeatureId: null, temporalRange: null, temporalField: null, datasetLayerStyles: {}, datasetOrder: [] }),
            viewport: () => ({ layout: { type: "viewport" as const, id: "v1", viewport: "chat" as const }, activeId: null }),
            settings: () => ({ modelId: null, taskHandler: "simple" }),
            datasets: () => [],
        },
        ops: { invoke: vi.fn(), list: vi.fn().mockReturnValue([]), get: vi.fn() },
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

    beforeEach(() => {
        storageMap.clear();
        vi.clearAllMocks();
    });

    it("returns context with correct pluginId", () => {
        const ctx = createPluginContext("my-plugin", client, deps);
        expect(ctx.pluginId).toBe("my-plugin");
    });

    it("storage.set writes to localStorage with prefix", () => {
        const ctx = createPluginContext("p1", client, deps);
        ctx.storage.set("key", { value: 42 });
        expect(mockLocalStorage.setItem).toHaveBeenCalledWith(
            "fangorn-plugin:p1:key",
            JSON.stringify({ value: 42 }),
        );
    });

    it("storage.get reads and parses JSON", () => {
        const ctx = createPluginContext("p1", client, deps);
        storageMap.set("fangorn-plugin:p1:key", JSON.stringify({ value: 42 }));
        expect(ctx.storage.get("key")).toEqual({ value: 42 });
    });

    it("storage.get returns null on parse error", () => {
        const ctx = createPluginContext("p1", client, deps);
        storageMap.set("fangorn-plugin:p1:bad", "not-json{");
        expect(ctx.storage.get("bad")).toBeNull();
    });

    it("storage.remove removes with prefix", () => {
        const ctx = createPluginContext("p1", client, deps);
        ctx.storage.remove("key");
        expect(mockLocalStorage.removeItem).toHaveBeenCalledWith("fangorn-plugin:p1:key");
    });

    it("log methods prefix output with plugin ID", () => {
        const infoSpy = vi.spyOn(console, "info").mockImplementation(() => {});
        const ctx = createPluginContext("p1", client, deps);
        ctx.log.info("hello", "world");
        expect(infoSpy).toHaveBeenCalledWith("[p1]", "hello", "world");
        infoSpy.mockRestore();
    });

    // Every level, not just info: each is a separate arrow that names its own
    // console method, so a copy-paste slip (warn logging through console.error)
    // is invisible until someone reads the wrong severity in a real incident.
    it.each([
        ["debug", "debug"],
        ["info", "info"],
        ["warn", "warn"],
        ["error", "error"],
    ] as const)(
        "log.%s writes through console.%s with the plugin prefix",
        (level, consoleMethod) => {
            const spy = vi
                .spyOn(console, consoleMethod)
                .mockImplementation(() => {});
            const ctx = createPluginContext("p1", client, deps);
            ctx.log[level]("msg", { detail: 1 });
            expect(spy).toHaveBeenCalledWith("[p1]", "msg", { detail: 1 });
            spy.mockRestore();
        },
    );

    it("storage.get returns null for a key that was never set", () => {
        // The falsy-`raw` branch, distinct from the JSON.parse catch below it:
        // an absent key is not a corrupt value, and both must read as null
        // rather than throwing into the plugin.
        const ctx = createPluginContext("p1", client, deps);
        expect(ctx.storage.get("never-written")).toBeNull();
    });
});

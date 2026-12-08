import { describe, it, expect, vi, beforeEach } from "vitest";
import { OperatorRegistry, matchRank } from "../src/operator.js";
import type { Operator, OperatorContext, OperatorResult } from "../src/operator.js";

function makeOperator(overrides: Partial<Operator> = {}): Operator {
    return {
        id: "test.op",
        label: "Test Operator",
        category: "test",
        execute: vi.fn().mockResolvedValue({ status: "ok" }),
        ...overrides,
    };
}

const mockContext: OperatorContext = {
    client: {} as any,
    workspace: null,
    selection: { selectedFeatureIds: [], visibleDatasetIds: [], focus: null, hoveredFeatureId: null, temporalRange: null, temporalField: null, datasetLayerStyles: {}, datasetOrder: [] },
    datasets: [],
    activeViewport: null,
    layout: { type: "viewport", id: "v1", viewport: "chat" },
};

describe("OperatorRegistry", () => {
    let registry: OperatorRegistry;

    beforeEach(() => {
        registry = new OperatorRegistry();
    });

    describe("register / unregister / get", () => {
        it("registers and retrieves an operator", () => {
            const op = makeOperator({ id: "op.1" });
            registry.register(op);
            expect(registry.get("op.1")).toBe(op);
        });

        it("overwrites on re-registration", () => {
            const op1 = makeOperator({ id: "op.1", label: "V1" });
            const op2 = makeOperator({ id: "op.1", label: "V2" });
            registry.register(op1);
            registry.register(op2);
            expect(registry.get("op.1")?.label).toBe("V2");
        });

        it("unregister removes an operator", () => {
            const op = makeOperator({ id: "op.1" });
            registry.register(op);
            registry.unregister("op.1");
            expect(registry.get("op.1")).toBeUndefined();
        });

        it("registerAll adds multiple operators", () => {
            const ops = [
                makeOperator({ id: "a" }),
                makeOperator({ id: "b" }),
            ];
            registry.registerAll(ops);
            expect(registry.get("a")).toBeDefined();
            expect(registry.get("b")).toBeDefined();
        });

        it("unregisterAll removes multiple operators", () => {
            registry.registerAll([
                makeOperator({ id: "a" }),
                makeOperator({ id: "b" }),
                makeOperator({ id: "c" }),
            ]);
            registry.unregisterAll(["a", "c"]);
            expect(registry.get("a")).toBeUndefined();
            expect(registry.get("b")).toBeDefined();
            expect(registry.get("c")).toBeUndefined();
        });
    });

    describe("list", () => {
        it("returns all operators when no category", () => {
            registry.registerAll([
                makeOperator({ id: "a", category: "chat" }),
                makeOperator({ id: "b", category: "map" }),
            ]);
            expect(registry.list()).toHaveLength(2);
        });

        it("filters by category", () => {
            registry.registerAll([
                makeOperator({ id: "a", category: "chat" }),
                makeOperator({ id: "b", category: "map" }),
                makeOperator({ id: "c", category: "chat" }),
            ]);
            expect(registry.list("chat")).toHaveLength(2);
            expect(registry.list("map")).toHaveLength(1);
            expect(registry.list("unknown")).toHaveLength(0);
        });
    });

    describe("search", () => {
        beforeEach(() => {
            registry.registerAll([
                makeOperator({ id: "fangorn.chat.send", label: "Send Message", description: "Send a chat message" }),
                makeOperator({ id: "fangorn.map.zoom", label: "Zoom In", description: "Zoom the map" }),
                makeOperator({ id: "fangorn.data.export", label: "Export Data" }),
            ]);
        });

        it("matches by label (case-insensitive)", () => {
            expect(registry.search("send")).toHaveLength(1);
            expect(registry.search("SEND")).toHaveLength(1);
        });

        it("matches by description", () => {
            expect(registry.search("zoom the")).toHaveLength(1);
        });

        it("matches by ID", () => {
            expect(registry.search("fangorn.data")).toHaveLength(1);
        });

        it("returns empty for no match", () => {
            expect(registry.search("nonexistent")).toHaveLength(0);
        });
    });

    describe("search ranking", () => {
        it("ranks an exact label match first, whatever the registration order", () => {
            registry.registerAll([
                makeOperator({ id: "a.partial", label: "Probe Extended" }),
                makeOperator({ id: "b.other", label: "Other", description: "probe things" }),
                makeOperator({ id: "c.exact", label: "Probe" }),
            ]);
            expect(registry.search("probe").map((o) => o.id)).toEqual([
                "c.exact",
                "a.partial",
                "b.other",
            ]);
        });

        it("orders label prefix, word prefix, substring, then description/id", () => {
            registry.registerAll([
                makeOperator({ id: "x.desc", label: "Alpha", description: "has map inside" }),
                makeOperator({ id: "x.sub", label: "Remap Things" }),
                makeOperator({ id: "x.word", label: "Show Map Layer" }),
                makeOperator({ id: "x.prefix", label: "Mapping Tools" }),
            ]);
            expect(registry.search("map").map((o) => o.id)).toEqual([
                "x.prefix",
                "x.word",
                "x.sub",
                "x.desc",
            ]);
        });

        it("keeps registration order among equal ranks", () => {
            registry.registerAll([
                makeOperator({ id: "one", label: "Clear Selection" }),
                makeOperator({ id: "two", label: "Clear Focus" }),
            ]);
            expect(registry.search("clear").map((o) => o.id)).toEqual(["one", "two"]);
        });

        it("matchRank returns null when nothing matches", () => {
            expect(matchRank("zzz", "Label", "description")).toBeNull();
            expect(matchRank("Label", "label")).toBe(0);
        });
    });

    describe("invoke", () => {
        it("executes operator and returns result", async () => {
            const execute = vi.fn().mockResolvedValue({ status: "ok", data: 42 });
            registry.register(makeOperator({ id: "op.1", execute }));

            const result = await registry.invoke("op.1", mockContext, { x: 1 });
            expect(result).toEqual({ status: "ok", data: 42 });
            expect(execute).toHaveBeenCalledWith(mockContext, { x: 1 });
        });

        it("returns error for missing operator", async () => {
            const result = await registry.invoke("missing", mockContext);
            expect(result.status).toBe("error");
            expect((result as { message: string }).message).toContain("not found");
        });

        it("returns error when poll returns false", async () => {
            registry.register(makeOperator({
                id: "op.1",
                poll: () => false,
            }));
            const result = await registry.invoke("op.1", mockContext);
            expect(result.status).toBe("error");
            expect((result as { message: string }).message).toContain("not available");
        });

        it("wraps thrown errors in result", async () => {
            registry.register(makeOperator({
                id: "op.1",
                execute: vi.fn().mockRejectedValue(new Error("boom")),
            }));
            const result = await registry.invoke("op.1", mockContext);
            expect(result.status).toBe("error");
            expect((result as { message: string }).message).toBe("boom");
        });

        it("wraps a non-Error throw in result", async () => {
            // Nothing stops a plugin `throw "boom"`-ing a bare string, and the
            // String(err) arm is the only thing between that and an operator
            // result whose message reads "undefined".
            registry.register(makeOperator({
                id: "op.1",
                execute: vi.fn().mockRejectedValue("plain string failure"),
            }));
            const result = await registry.invoke("op.1", mockContext);
            expect(result.status).toBe("error");
            expect((result as { message: string }).message).toBe(
                "plain string failure",
            );
        });
    });

    describe("subscribe", () => {
        it("fires listener on register", () => {
            const listener = vi.fn();
            registry.subscribe(listener);
            registry.register(makeOperator({ id: "op.1" }));
            expect(listener).toHaveBeenCalledOnce();
        });

        it("fires listener on unregister", () => {
            registry.register(makeOperator({ id: "op.1" }));
            const listener = vi.fn();
            registry.subscribe(listener);
            registry.unregister("op.1");
            expect(listener).toHaveBeenCalledOnce();
        });

        it("unsubscribe stops notifications", () => {
            const listener = vi.fn();
            const unsub = registry.subscribe(listener);
            unsub();
            registry.register(makeOperator({ id: "op.1" }));
            expect(listener).not.toHaveBeenCalled();
        });

        it("listener errors are caught and logged", () => {
            const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
            const badListener = vi.fn().mockImplementation(() => { throw new Error("fail"); });
            const goodListener = vi.fn();

            registry.subscribe(badListener);
            registry.subscribe(goodListener);
            registry.register(makeOperator({ id: "op.1" }));

            expect(goodListener).toHaveBeenCalled();
            expect(errorSpy).toHaveBeenCalled();
            errorSpy.mockRestore();
        });
    });
});

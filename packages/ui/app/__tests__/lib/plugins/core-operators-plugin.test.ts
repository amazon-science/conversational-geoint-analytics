/**
 * CONTRACT (derived from @fangorn/plugins PluginManifest / Operator types and
 * the PluginRegistryProvider, which registers this manifest at startup):
 *
 * `coreOperatorsPlugin` packages the built-in operators (from
 * lib/plugins/core-operators) as a plugin manifest. Observable contract:
 *
 * 1. Identity: stable id "fangorn.core.operators" plus non-empty
 *    name/version/author so the registry can key and display it.
 * 2. `contributions.operators` exposes the full built-in operator set —
 *    the exact `coreOperators` list, not a subset, copy, or re-ordering —
 *    so every core operator becomes palette-discoverable and scriptable.
 * 3. That set covers all five operator families (viewport, selection,
 *    settings, chat, dataset) with unique "fangorn.<family>.<action>" ids,
 *    and each operator is executable (has an execute function), labeled,
 *    and categorized for command-palette grouping.
 * 4. `activate()` is callable without throwing (static contributions only).
 */

import { coreOperatorsPlugin } from "@/lib/plugins/core-operators-plugin";
import { coreOperators } from "@/lib/plugins/core-operators";

describe("coreOperatorsPlugin manifest", () => {
    it("has a stable registry identity", () => {
        expect(coreOperatorsPlugin.id).toBe("fangorn.core.operators");
        expect(coreOperatorsPlugin.name).toBe("Core Operators");
        expect(coreOperatorsPlugin.version).toBe("1.0.0");
        expect(coreOperatorsPlugin.author).toBe("Fangorn");
        expect(coreOperatorsPlugin.description).toContain("operators");
    });

    it("contributes exactly the coreOperators list (same array identity)", () => {
        // Registry consumers rely on getting the complete built-in set;
        // a filtered/copied list could silently drop operators.
        expect(coreOperatorsPlugin.contributions?.operators).toBe(coreOperators);
    });

    it("exposes a non-empty operator set covering all five operator families", () => {
        const operators = coreOperatorsPlugin.contributions?.operators ?? [];
        expect(operators.length).toBeGreaterThan(0);

        const families = new Set(operators.map((op) => op.id.split(".")[1]));
        expect(families).toEqual(
            new Set(["viewport", "selection", "settings", "chat", "dataset"])
        );
    });

    it("every contributed operator has a unique fangorn-namespaced id and is executable", () => {
        const operators = coreOperatorsPlugin.contributions?.operators ?? [];
        const ids = operators.map((op) => op.id);

        expect(new Set(ids).size).toBe(ids.length);
        for (const op of operators) {
            expect(op.id).toMatch(/^fangorn\.[a-z_]+\.[a-z_]+$/);
            expect(typeof op.execute).toBe("function");
            expect(op.label.length).toBeGreaterThan(0);
            expect(op.category.length).toBeGreaterThan(0);
        }
    });

    it("declares no viewport or renderer contributions (operators only)", () => {
        expect(coreOperatorsPlugin.contributions?.viewports).toBeUndefined();
        expect(coreOperatorsPlugin.contributions?.eventRenderers).toBeUndefined();
    });

    it("activate() runs without throwing", () => {
        expect(() => coreOperatorsPlugin.activate?.()).not.toThrow();
    });
});

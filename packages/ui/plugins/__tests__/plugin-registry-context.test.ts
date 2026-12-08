/**
 * PluginRegistryContext — React context carrying the PluginRegistry.
 *
 * Contract:
 * - Consumers outside any provider read `null` (safe default that lets
 *   hooks detect a missing provider and throw a useful error).
 * - Consumers inside a provider read the exact registry instance that
 *   was supplied (no wrapping/cloning).
 */

import { describe, it, expect, vi } from "vitest";
import { createElement, useContext } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { PluginRegistryContext } from "../src/hooks/plugin-registry-context.js";
import { PluginRegistry } from "../src/registry.js";

function readContextDuringRender(): {
    element: React.ReactElement;
    getValue: () => PluginRegistry | null | undefined;
} {
    let captured: PluginRegistry | null | undefined;
    function Probe() {
        captured = useContext(PluginRegistryContext);
        return null;
    }
    return {
        element: createElement(Probe),
        getValue: () => captured,
    };
}

describe("PluginRegistryContext", () => {
    it("defaults to null when no provider is present", () => {
        const { element, getValue } = readContextDuringRender();
        renderToStaticMarkup(element);
        expect(getValue()).toBeNull();
    });

    it("provides the exact registry instance to consumers", () => {
        const registry = new PluginRegistry(
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            {} as any,
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            { getState: {}, ops: { invoke: vi.fn() }, on: {} } as any,
        );
        const { element, getValue } = readContextDuringRender();
        renderToStaticMarkup(
            createElement(
                PluginRegistryContext.Provider,
                { value: registry },
                element,
            ),
        );
        expect(getValue()).toBe(registry);
    });
});

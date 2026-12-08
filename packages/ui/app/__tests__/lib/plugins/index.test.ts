/**
 * CONTRACT: lib/plugins/index.ts is the public barrel for built-in plugins.
 * Consumers (e.g. PluginRegistryProvider) may import from "@/lib/plugins"
 * and must receive the exact same manifest objects as the individual
 * modules export:
 *  - coreViewportsPlugin (=== ./core-viewports-plugin export)
 *  - coreRenderersPlugin (=== ./core-renderers-plugin export)
 *  - coreOperatorsPlugin (=== ./core-operators-plugin export)
 * Identity matters: the plugin registry keys manifests by object, so a
 * re-wrapped or divergent export would register duplicate plugins.
 */

// No mocks needed: the renderers plugin imports plain React components
// (heavy deps like react-markdown are already mapped in jest.config.js),
// and the viewports plugin only lazy-imports viewport modules when its
// loaders are invoked — which this file never does.

import * as barrel from "@/lib/plugins";
import { coreViewportsPlugin } from "@/lib/plugins/core-viewports-plugin";
import { coreRenderersPlugin } from "@/lib/plugins/core-renderers-plugin";
import { coreOperatorsPlugin } from "@/lib/plugins/core-operators-plugin";

describe("lib/plugins barrel", () => {
    it("re-exports the exact core plugin manifests", () => {
        expect(barrel.coreViewportsPlugin).toBe(coreViewportsPlugin);
        expect(barrel.coreRenderersPlugin).toBe(coreRenderersPlugin);
        expect(barrel.coreOperatorsPlugin).toBe(coreOperatorsPlugin);
    });

    it("exports three distinct plugin manifests with unique ids", () => {
        const ids = [
            barrel.coreViewportsPlugin.id,
            barrel.coreRenderersPlugin.id,
            barrel.coreOperatorsPlugin.id,
        ];
        expect(new Set(ids).size).toBe(3);
        for (const id of ids) {
            expect(id).toMatch(/^fangorn\.core\./);
        }
    });
});

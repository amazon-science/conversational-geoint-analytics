/**
 * @fangorn/plugins — Plugin runtime, operator system, and contribution registry.
 *
 * This package provides the plugin system for Fangorn:
 *  - Operators: registered, discoverable, scriptable actions
 *  - Plugins: self-contained packages with manifests, lifecycle, and contributions
 *  - Contributions: viewports, event renderers, panels, menus, keyboard shortcuts
 */

// Operators
export {
    OperatorRegistry,
    matchRank,
    rankMatches,
    type Operator,
    type OperatorChoice,
    type OperatorPaletteEntry,
    type OperatorPrompt,
    type OperatorContext,
    type OperatorResult,
} from "./operator";

// Plugin manifest & lifecycle
export {
    type PluginManifest,
    type PluginContributions,
} from "./manifest";

// Plugin context
export {
    type PluginContext,
    createPluginContext,
} from "./context";

// Plugin registry
export { PluginRegistry } from "./registry";

// Contribution types
export * from "./contributions/index";

// React hooks
export { PluginRegistryContext } from "./hooks/index";

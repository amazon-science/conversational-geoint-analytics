/**
 * PluginManifest — the plugin descriptor and lifecycle interface.
 *
 * A plugin is a self-contained package that declares:
 *  - Identity (id, name, version)
 *  - Dependencies (other plugins it requires)
 *  - Contributions (viewports, event renderers, operators, panels, menus, keymaps)
 *  - Lifecycle hooks (activate / deactivate)
 *
 * Built-in viewports and event renderers are themselves plugins,
 * ensuring the plugin API is capable enough for first-party use.
 */

import type { Operator } from "./operator";
import type { ViewportContribution } from "./contributions/viewport";
import type { EventRendererContribution } from "./contributions/event-renderer";
import type { PanelContribution } from "./contributions/panel";
import type { MenuContribution } from "./contributions/menu";
import type { KeymapContribution } from "./contributions/keymap";
import type { PluginContext } from "./context";

export interface PluginContributions {
    /** Scriptable operators. */
    operators?: Operator[];

    /** New viewport types. */
    viewports?: ViewportContribution[];

    /** Custom event renderers for streaming event types. */
    eventRenderers?: EventRendererContribution[];

    /** UI panels (sidebar, toolbar, properties). */
    panels?: PanelContribution[];

    /** Menu items (context menus, header menus). */
    menus?: MenuContribution[];

    /** Keyboard shortcuts. */
    keymap?: KeymapContribution[];

    /** Plugin-specific preferences schema (future). */
    preferences?: Record<string, unknown>;
}

export interface PluginManifest {
    /** Globally unique plugin ID, e.g. "fangorn.viewport.map". */
    id: string;

    /** Human-readable name, e.g. "Map Viewport". */
    name: string;

    /** Semver version string. */
    version: string;

    /** Plugin author. */
    author?: string;

    /** Description shown in plugin manager. */
    description?: string;

    /** Other plugin IDs this plugin requires. */
    dependencies?: string[];

    /**
     * Semver range for @fangorn/core compatibility.
     * e.g. ">=0.1.0"
     */
    fangornVersion?: string;

    /** Static contributions declared upfront. */
    contributions: PluginContributions;

    /**
     * Called when the plugin is activated.
     * Can perform async setup, register dynamic contributions via ctx.
     */
    activate(ctx: PluginContext): void | Promise<void>;

    /**
     * Called when the plugin is deactivated.
     * Should clean up any resources not managed by the registry.
     */
    deactivate?(ctx: PluginContext): void | Promise<void>;
}

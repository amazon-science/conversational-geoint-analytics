/**
 * PluginRegistry — manages plugin lifecycle and merges contributions.
 *
 * Handles install → activate → deactivate → uninstall flow.
 * Performs dependency resolution via topological sort.
 * Merges contributions from all active plugins into queryable registries.
 */

import type { ComponentType } from "react";
import type { FangornClient } from "@fangorn/core";
import type { PluginManifest } from "./manifest";
import type { PluginContext } from "./context";
import { createPluginContext } from "./context";
import { OperatorRegistry } from "./operator";

import type {
    ViewportContribution,
    ViewportScope,
} from "./contributions/viewport";
import type { EventRendererProps, EventRendererContribution } from "./contributions/event-renderer";
import type { PanelContribution } from "./contributions/panel";
import type { MenuContribution } from "./contributions/menu";
import type { KeymapContribution } from "./contributions/keymap";

type PluginStatus = "installed" | "active" | "inactive";

interface PluginEntry {
    manifest: PluginManifest;
    status: PluginStatus;
    context?: PluginContext;
}

//: Returned for a scope with no viewports. A fresh Map each call would break
//: useSyncExternalStore's stable-reference requirement.
const EMPTY_VIEWPORTS: Map<string, ViewportContribution> = new Map();

export class PluginRegistry {
    private plugins = new Map<string, PluginEntry>();
    private viewports = new Map<string, ViewportContribution>();
    private eventRenderers = new Map<
        string,
        { contribution: EventRendererContribution; pluginId: string }
    >();
    private panels: Array<PanelContribution & { pluginId: string }> = [];
    private menus: Array<MenuContribution & { pluginId: string }> = [];
    private keymaps: Array<KeymapContribution & { pluginId: string }> = [];
    private listeners = new Set<() => void>();

    // Cached snapshots for useSyncExternalStore (must be referentially stable)
    private pluginListSnapshot: PluginManifest[] = [];
    private viewportSnapshot: Map<string, ViewportContribution> = new Map();
    //: Per-scope snapshots, rebuilt alongside the full one. Cached rather than
    //: filtered on read because `getSnapshot` for useSyncExternalStore must
    //: return a stable reference — filtering per call yields a new Map every
    //: render and spins React forever.
    private viewportSnapshotByScope: Map<
        ViewportScope,
        Map<string, ViewportContribution>
    > = new Map();

    /** The global operator registry shared across all plugins. */
    readonly operators: OperatorRegistry;

    constructor(
        private readonly client: FangornClient,
        private readonly contextDeps: Parameters<typeof createPluginContext>[2],
        operators?: OperatorRegistry,
    ) {
        this.operators = operators ?? new OperatorRegistry();
    }

    /**
     * Run operators the way plugins do (`PluginContext.ops`): the host
     * builds the context and notifies `operatorExecuted` listeners. App UI
     * that runs operators (command palette, shortcuts) should use this
     * rather than `operators.invoke`, so every caller gets the same context
     * and lifecycle.
     */
    get ops(): PluginContext["ops"] {
        return this.contextDeps.ops;
    }

    // -----------------------------------------------------------------------
    // Plugin lifecycle
    // -----------------------------------------------------------------------

    /** Register a plugin manifest. Does not activate it. */
    async install(manifest: PluginManifest): Promise<void> {
        if (this.plugins.has(manifest.id)) {
            console.warn(
                `Plugin ${manifest.id} is already installed. Replacing.`,
            );
            await this.uninstall(manifest.id);
        }
        this.plugins.set(manifest.id, {
            manifest,
            status: "installed",
        });
        this.notify();
    }

    /** Remove a plugin. Deactivates first if active. */
    async uninstall(pluginId: string): Promise<void> {
        const entry = this.plugins.get(pluginId);
        if (!entry) return;

        if (entry.status === "active") {
            await this.deactivate(pluginId);
        }
        this.plugins.delete(pluginId);
        this.notify();
    }

    /**
     * Activate a plugin: resolve dependencies, call activate(), register contributions.
     */
    async activate(pluginId: string): Promise<void> {
        const entry = this.plugins.get(pluginId);
        if (!entry) {
            throw new Error(`Plugin not found: ${pluginId}`);
        }
        if (entry.status === "active") return;

        // Check dependencies
        for (const depId of entry.manifest.dependencies ?? []) {
            const dep = this.plugins.get(depId);
            if (!dep || dep.status !== "active") {
                throw new Error(
                    `Plugin ${pluginId} requires ${depId} to be active`,
                );
            }
        }

        // Create context
        const ctx = createPluginContext(
            pluginId,
            this.client,
            this.contextDeps,
        );

        try {
            await entry.manifest.activate(ctx);
            this.registerContributions(pluginId, entry.manifest);
            entry.status = "active";
            entry.context = ctx;
        } catch (err) {
            // Rollback: remove any partially registered contributions
            this.unregisterContributions(pluginId, entry.manifest);
            entry.context = undefined;
            throw err;
        } finally {
            this.notify();
        }
    }

    /**
     * Deactivate a plugin: call deactivate(), unregister contributions.
     */
    async deactivate(pluginId: string): Promise<void> {
        const entry = this.plugins.get(pluginId);
        if (!entry || entry.status !== "active") return;

        // Unregister contributions
        this.unregisterContributions(pluginId, entry.manifest);

        // Call deactivate hook
        if (entry.context) {
            await entry.manifest.deactivate?.(entry.context);
        }

        entry.status = "inactive";
        entry.context = undefined;
        this.notify();
    }

    /**
     * Install and activate multiple plugins in dependency order.
     */
    async activateAll(
        manifests: PluginManifest[],
    ): Promise<{ failed: Array<{ id: string; error: Error }> }> {
        // Install all first
        for (const m of manifests) {
            await this.install(m);
        }

        // Topological sort by dependencies
        const sorted = this.topologicalSort(
            manifests.map((m) => m.id),
        );

        // Activate in order, collecting failures
        const failed: Array<{ id: string; error: Error }> = [];
        for (const id of sorted) {
            try {
                await this.activate(id);
            } catch (err) {
                failed.push({
                    id,
                    error: err instanceof Error
                        ? err
                        : new Error(String(err)),
                });
            }
        }
        return { failed };
    }

    // -----------------------------------------------------------------------
    // Queries
    // -----------------------------------------------------------------------

    getPlugin(id: string): PluginManifest | undefined {
        return this.plugins.get(id)?.manifest;
    }

    listPlugins(): PluginManifest[] {
        return this.pluginListSnapshot;
    }

    isActive(id: string): boolean {
        return this.plugins.get(id)?.status === "active";
    }

    /**
     * Merged viewport types from all active plugins.
     *
     * Pass a scope to get only the viewports that surface owns. This is how the
     * workspace shell and the platform-admin pane stay separate: each asks for
     * its own scope, so a platform surface cannot appear where a workspace
     * member could reach it, and the admin pane needs no denylist to keep chat
     * out — chat is simply workspace-scoped.
     *
     * A contribution with no `scope` counts as `"workspace"`, so an existing
     * plugin keeps its current home without being edited.
     */
    getViewportTypes(scope?: ViewportScope): Map<string, ViewportContribution> {
        if (scope === undefined) return this.viewportSnapshot;
        return this.viewportSnapshotByScope.get(scope) ?? EMPTY_VIEWPORTS;
    }

    /** Get the best event renderer for a given event type (highest priority wins). */
    getEventRenderer(
        eventType: string,
    ): ComponentType<EventRendererProps> | null {
        const entry = this.eventRenderers.get(eventType);
        return entry?.contribution.component ?? null;
    }

    /** Get panels for a given placement. */
    getPanels(
        placement: string,
    ): Array<PanelContribution & { pluginId: string }> {
        return this.panels
            .filter((p) => p.placement === placement)
            .sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
    }

    /** Get menu items for a given parent menu. */
    getMenuItems(
        parent: string,
    ): Array<MenuContribution & { pluginId: string }> {
        return this.menus
            .filter((m) => m.parent === parent)
            .sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
    }

    /** Get all keyboard shortcut mappings. */
    getKeymap(): Array<KeymapContribution & { pluginId: string }> {
        return [...this.keymaps];
    }

    /** Subscribe to registry changes. Returns unsubscribe function. */
    subscribe(listener: () => void): () => void {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    }

    // -----------------------------------------------------------------------
    // Contribution management (internal)
    // -----------------------------------------------------------------------

    private registerContributions(
        pluginId: string,
        manifest: PluginManifest,
    ): void {
        const c = manifest.contributions;

        if (c.operators) {
            this.operators.registerAll(c.operators);
        }

        if (c.viewports) {
            for (const v of c.viewports) {
                this.viewports.set(v.type, v);
            }
        }

        if (c.eventRenderers) {
            for (const r of c.eventRenderers) {
                const existing = this.eventRenderers.get(r.eventType);
                if (
                    !existing ||
                    (r.priority ?? 0) >= (existing.contribution.priority ?? 0)
                ) {
                    this.eventRenderers.set(r.eventType, {
                        contribution: r,
                        pluginId,
                    });
                }
            }
        }

        if (c.panels) {
            this.panels.push(
                ...c.panels.map((p) => ({ ...p, pluginId })),
            );
        }

        if (c.menus) {
            this.menus.push(
                ...c.menus.map((m) => ({ ...m, pluginId })),
            );
        }

        if (c.keymap) {
            this.keymaps.push(
                ...c.keymap.map((k) => ({ ...k, pluginId })),
            );
        }
    }

    private unregisterContributions(
        pluginId: string,
        manifest: PluginManifest,
    ): void {
        const c = manifest.contributions;

        if (c.operators) {
            this.operators.unregisterAll(c.operators.map((o) => o.id));
        }

        if (c.viewports) {
            for (const v of c.viewports) {
                if (this.viewports.get(v.type) === v) {
                    this.viewports.delete(v.type);
                }
            }
        }

        if (c.eventRenderers) {
            for (const r of c.eventRenderers) {
                const existing = this.eventRenderers.get(r.eventType);
                if (existing?.pluginId === pluginId) {
                    this.eventRenderers.delete(r.eventType);
                }
            }
        }

        this.panels = this.panels.filter((p) => p.pluginId !== pluginId);
        this.menus = this.menus.filter((m) => m.pluginId !== pluginId);
        this.keymaps = this.keymaps.filter(
            (k) => k.pluginId !== pluginId,
        );
    }

    // -----------------------------------------------------------------------
    // Topological sort
    // -----------------------------------------------------------------------

    private topologicalSort(pluginIds: string[]): string[] {
        const visited = new Set<string>();
        const sorted: string[] = [];
        const visiting = new Set<string>();

        const visit = (id: string) => {
            if (visited.has(id)) return;
            if (visiting.has(id)) {
                throw new Error(
                    `Circular plugin dependency detected: ${id}`,
                );
            }
            visiting.add(id);

            const entry = this.plugins.get(id);
            if (entry) {
                for (const dep of entry.manifest.dependencies ?? []) {
                    if (pluginIds.includes(dep)) {
                        visit(dep);
                    }
                }
            }

            visiting.delete(id);
            visited.add(id);
            sorted.push(id);
        };

        for (const id of pluginIds) {
            visit(id);
        }

        return sorted;
    }

    private notify(): void {
        // Rebuild cached snapshots before notifying — ensures
        // useSyncExternalStore getSnapshot returns stable references.
        this.pluginListSnapshot = Array.from(
            this.plugins.values(),
        ).map((e) => e.manifest);
        this.viewportSnapshot = new Map(this.viewports);
        const byScope = new Map<
            ViewportScope,
            Map<string, ViewportContribution>
        >([
            ["workspace", new Map()],
            ["platform", new Map()],
        ]);
        for (const [type, contribution] of this.viewports) {
            byScope.get(contribution.scope ?? "workspace")?.set(type, contribution);
        }
        this.viewportSnapshotByScope = byScope;

        for (const listener of this.listeners) {
            try {
                listener();
            } catch (err) {
                console.error("Plugin registry listener error:", err);
            }
        }
    }
}

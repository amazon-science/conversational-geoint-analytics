/**
 * PluginContext — the API surface available to plugins.
 *
 * This is the controlled interface plugins interact with. It provides:
 *  - API clients (via FangornClient)
 *  - State access (read-only views of application state)
 *  - Operator invocation (invoke any registered operator)
 *  - Event subscriptions (react to streaming events, selection changes, etc.)
 *  - Scoped storage and logging
 *
 * Plugins receive a PluginContext in their activate() and deactivate() hooks.
 * They should NOT import stores or other internals directly.
 */

import type {
    FangornClient,
    Workspace,
    LayoutNode,
    WorkspaceObject,
    Dimensions,
    Annotation,
    StreamingEvent,
    ObjectCapabilities,
} from "@fangorn/core";
import type { SelectionState, EntityFocus } from "@fangorn/react";
import type { OperatorResult } from "./operator";
import type { Operator } from "./operator";

export interface PluginContext {
    /** The plugin's unique ID. */
    pluginId: string;

    /** Full API access to Fangorn services. */
    client: FangornClient;

    state: {
        workspace(): Workspace | null;
        selection(): SelectionState;
        viewport(): { layout: LayoutNode; activeId: string | null };
        settings(): { modelId: string | null; taskHandler: string };
        workspaceObjects(): WorkspaceObject[];
        objectCapabilities(): Record<string, ObjectCapabilities>;
        objectDimensions(id: string): Dimensions | null;
        objectAnnotations(id: string): Annotation[] | null;
        /** @deprecated Use workspaceObjects(). */
        datasets(): WorkspaceObject[];
    };

    /** Operator invocation — invoke any registered operator by ID. */
    ops: {
        invoke(
            operatorId: string,
            params?: unknown,
        ): Promise<OperatorResult>;
        list(category?: string): Operator[];
        get(operatorId: string): Operator | undefined;
    };

    /** Event subscriptions. Each returns an unsubscribe function. */
    on: {
        /** Subscribe to streaming events of a specific type, or "*" for all. */
        event(
            type: string,
            handler: (event: StreamingEvent) => void,
        ): () => void;
        /** Subscribe to feature selection changes. */
        selectionChange(handler: (ids: string[]) => void): () => void;
        /** Subscribe to focus changes (dataset, feature, chat, artifact). */
        focusChange(handler: (focus: EntityFocus) => void): () => void;
        /** Subscribe to layer visibility changes. */
        visibilityChange(handler: (ids: string[]) => void): () => void;
        /** Subscribe to feature hover changes. */
        hoverChange(handler: (featureId: string | null) => void): () => void;
        /** Subscribe to dataset list changes (add, remove, status update). */
        datasetChange(handler: (datasets: WorkspaceObject[]) => void): () => void;
        /** Subscribe to workspace changes. */
        workspaceChange(
            handler: (workspace: Workspace | null) => void,
        ): () => void;
        operatorExecuted(
            handler: (operatorId: string, params: unknown) => void,
        ): () => void;
        capabilityChange(
            handler: (caps: Record<string, ObjectCapabilities>) => void,
        ): () => void;
    };

    /** Plugin-scoped key-value storage (localStorage wrapper). */
    storage: {
        get<T>(key: string): T | null;
        set<T>(key: string, value: T): void;
        remove(key: string): void;
    };

    /** Namespaced logging. */
    log: {
        debug(...args: unknown[]): void;
        info(...args: unknown[]): void;
        warn(...args: unknown[]): void;
        error(...args: unknown[]): void;
    };
}

/**
 * Create a PluginContext for a specific plugin.
 *
 * This factory is called by the PluginRegistry when activating a plugin.
 * It wires up the context to the actual application state and services.
 */
export function createPluginContext(
    pluginId: string,
    client: FangornClient,
    deps: {
        getState: PluginContext["state"];
        ops: PluginContext["ops"];
        on: PluginContext["on"];
    },
): PluginContext {
    const storagePrefix = `fangorn-plugin:${pluginId}:`;

    return {
        pluginId,
        client,

        state: deps.getState,
        ops: deps.ops,
        on: deps.on,

        storage: {
            get<T>(key: string): T | null {
                try {
                    const raw = localStorage.getItem(
                        `${storagePrefix}${key}`,
                    );
                    return raw ? JSON.parse(raw) : null;
                } catch {
                    return null;
                }
            },
            set<T>(key: string, value: T): void {
                localStorage.setItem(
                    `${storagePrefix}${key}`,
                    JSON.stringify(value),
                );
            },
            remove(key: string): void {
                localStorage.removeItem(`${storagePrefix}${key}`);
            },
        },

        log: {
            debug: (...args) =>
                console.debug(`[${pluginId}]`, ...args),
            info: (...args) =>
                console.info(`[${pluginId}]`, ...args),
            warn: (...args) =>
                console.warn(`[${pluginId}]`, ...args),
            error: (...args) =>
                console.error(`[${pluginId}]`, ...args),
        },
    };
}

/**
 * Operator system — registered, discoverable, scriptable commands.
 *
 * Every meaningful action in Fangorn is an Operator: a registered,
 * discoverable, scriptable command. The UI calls operators; plugins
 * register operators; scripts invoke operators directly.
 *
 * Operators enable:
 *  - Command palette (Ctrl+K): enumerate all operators, fuzzy search, invoke
 *  - Macro recording: record sequences of operator invocations for replay
 *  - Scripting console: run operators with parameters directly
 *  - Plugin extensibility: plugins register new operators alongside built-in ones
 */

import type {
    FangornClient,
    Workspace,
    LayoutNode,
    WorkspaceObject,
    ObjectCapabilities,
} from "@fangorn/core";
import type { SelectionState } from "@fangorn/react";

// ---------------------------------------------------------------------------
// Operator interfaces
// ---------------------------------------------------------------------------

/**
 * An Operator is a parameterized, scriptable action.
 *
 * @example
 * const sendOp: Operator<{ chatId: string; content: string }> = {
 *   id: "fangorn.chat.send",
 *   label: "Send Message",
 *   category: "chat",
 *   async execute(ctx, params) {
 *     await ctx.client.entmoot.createChat({ ... });
 *     return { status: "ok" };
 *   },
 *   poll(ctx) { return ctx.workspace !== null; },
 * };
 */
export interface Operator<P = unknown> {
    /** Globally unique operator ID, e.g. "fangorn.chat.send". */
    id: string;

    /** Human-readable label for menus and command palette. */
    label: string;

    /** Category for grouping, e.g. "chat", "viewport", "dataset", "map". */
    category: string;

    /** Optional description shown in tooltips / command palette. */
    description?: string;

    /**
     * JSON Schema for the operator's parameters.
     * Enables auto-generated UI for parameter input and validation.
     */
    schema?: Record<string, unknown>;

    /** Execute the operation. */
    execute(ctx: OperatorContext, params: P): Promise<OperatorResult>;

    /**
     * Can this operator run right now? Return false to grey out
     * in menus / command palette. If omitted, operator is always available.
     */
    poll?(ctx: OperatorContext): boolean;

    /**
     * Optional default keyboard shortcut, e.g. "mod+shift+m". The app binds
     * it globally, so only set one the app can actually receive.
     */
    shortcut?: string;

    /**
     * How the command palette offers this operator.
     *
     * - omitted: listed, and invoked with no params. Only right for an
     *   operator that needs no input.
     * - `false`: not listed. The operator stays invocable from scripts and
     *   plugins; use this when the palette can't supply its inputs.
     * - an entry: listed, with its params built from context (`params`) or
     *   chosen by the user (`prompt`).
     */
    palette?: false | OperatorPaletteEntry<P>;
}

/** One choice offered by an {@link OperatorPrompt}. */
export interface OperatorChoice {
    /** Value handed to {@link OperatorPrompt.toParams}. */
    value: string;
    /** Text shown in the palette. */
    label: string;
}

/**
 * A palette prompt: after the user picks the command, the palette lists
 * `choices`, and running the chosen one invokes the operator with
 * `toParams(value)`.
 */
export interface OperatorPrompt<P = unknown> {
    /** Placeholder shown in the palette input while choosing. */
    placeholder: string;
    /** The choices available now. With none, the command isn't listed. */
    choices(ctx: OperatorContext): OperatorChoice[];
    /** Build the operator's params from the chosen value. */
    toParams(value: string, ctx: OperatorContext): P;
}

/** How the palette supplies an operator's params. */
export interface OperatorPaletteEntry<P = unknown> {
    /**
     * Params resolved from context. Return null when they can't be resolved
     * now; the command is then not listed.
     */
    params?(ctx: OperatorContext): P | null;
    /** Ask the user for the params instead. */
    prompt?: OperatorPrompt<P>;
}

/**
 * Context provided to operators when they execute.
 * Gives controlled access to application state without exposing raw stores.
 */
export interface OperatorContext {
    client: FangornClient;
    workspace: Workspace | null;
    selection: SelectionState;
    workspaceObjects: WorkspaceObject[];
    objectCapabilities: Record<string, ObjectCapabilities>;
    spatialObjects: WorkspaceObject[];
    temporalObjects: WorkspaceObject[];
    activeViewport: { id: string; type: string } | null;
    layout: LayoutNode;
    /** @deprecated Use workspaceObjects. */
    datasets: WorkspaceObject[];
}

export type OperatorResult =
    | { status: "ok"; data?: unknown }
    | { status: "cancelled" }
    | { status: "error"; message: string };

// ---------------------------------------------------------------------------
// Matching
// ---------------------------------------------------------------------------

/**
 * Rank how well `query` matches `label` (lower is better), or null for no
 * match. Case-insensitive: exact label 0, label prefix 1, prefix of a word
 * in the label 2, label substring 3, substring of any `secondary` text 4.
 */
export function matchRank(
    query: string,
    label: string,
    ...secondary: Array<string | undefined>
): number | null {
    const q = query.trim().toLowerCase();
    const l = label.toLowerCase();
    if (!q) return 3;
    if (l === q) return 0;
    if (l.startsWith(q)) return 1;
    if (l.split(/\s+/).some((word) => word.startsWith(q))) return 2;
    if (l.includes(q)) return 3;
    if (secondary.some((text) => text?.toLowerCase().includes(q))) return 4;
    return null;
}

/**
 * Filter `items` to those matching `query`, best match first. Ties keep
 * their input order (Array.prototype.sort is stable).
 */
export function rankMatches<T>(
    items: readonly T[],
    query: string,
    fields: (item: T) => [label: string, ...secondary: Array<string | undefined>],
): T[] {
    return items
        .map((item) => ({ item, rank: matchRank(query, ...fields(item)) }))
        .filter((m): m is { item: T; rank: number } => m.rank !== null)
        .sort((a, b) => a.rank - b.rank)
        .map((m) => m.item);
}

// ---------------------------------------------------------------------------
// OperatorRegistry — where operators live
// ---------------------------------------------------------------------------

export class OperatorRegistry {
    private operators = new Map<string, Operator>();
    private listeners = new Set<() => void>();

    // Cached snapshots for useSyncExternalStore (referentially stable)
    private allSnapshot: Operator[] = [];
    private categorySnapshots = new Map<string, Operator[]>();

    /** Register an operator. Overwrites if ID already exists. */
    register(op: Operator): void {
        this.operators.set(op.id, op);
        this.notify();
    }

    /** Unregister an operator by ID. */
    unregister(id: string): void {
        this.operators.delete(id);
        this.notify();
    }

    /** Register multiple operators at once. */
    registerAll(ops: Operator[]): void {
        for (const op of ops) {
            this.operators.set(op.id, op);
        }
        this.notify();
    }

    /** Unregister multiple operators by IDs. */
    unregisterAll(ids: string[]): void {
        for (const id of ids) {
            this.operators.delete(id);
        }
        this.notify();
    }

    /** Get an operator by ID. */
    get(id: string): Operator | undefined {
        return this.operators.get(id);
    }

    /** List all operators, optionally filtered by category. */
    list(category?: string): Operator[] {
        if (!category) return this.allSnapshot;
        return this.categorySnapshots.get(category) ?? [];
    }

    /**
     * Search operators by label, description or id (case-insensitive),
     * best match first: an exact label match ranks first, then label
     * prefixes, word prefixes and substrings, then description/id matches.
     * Ties keep registration order. See {@link matchRank}.
     */
    search(query: string): Operator[] {
        return rankMatches(Array.from(this.operators.values()), query, (op) => [
            op.label,
            op.description,
            op.id,
        ]);
    }

    /** Execute an operator by ID with the given context and params. */
    async invoke(
        id: string,
        ctx: OperatorContext,
        params?: unknown,
    ): Promise<OperatorResult> {
        const op = this.operators.get(id);
        if (!op) {
            return {
                status: "error",
                message: `Operator not found: ${id}`,
            };
        }
        if (op.poll && !op.poll(ctx)) {
            return {
                status: "error",
                message: `Operator ${id} is not available in current context`,
            };
        }
        try {
            return await op.execute(ctx, params);
        } catch (err) {
            return {
                status: "error",
                message: err instanceof Error
                    ? err.message
                    : String(err),
            };
        }
    }

    /** Subscribe to registry changes (operator added/removed). */
    subscribe(listener: () => void): () => void {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    }

    private notify(): void {
        // Rebuild cached snapshots before notifying
        this.allSnapshot = Array.from(this.operators.values());
        this.categorySnapshots.clear();
        for (const op of this.allSnapshot) {
            const list = this.categorySnapshots.get(op.category);
            if (list) {
                list.push(op);
            } else {
                this.categorySnapshots.set(op.category, [op]);
            }
        }

        for (const listener of this.listeners) {
            try {
                listener();
            } catch (err) {
                console.error("Operator registry listener error:", err);
            }
        }
    }
}

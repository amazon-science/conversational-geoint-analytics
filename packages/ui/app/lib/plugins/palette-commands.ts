"use client";

/**
 * What the command palette lists, in what order, and with which params.
 *
 * The palette renders, highlights and invokes from the one array that
 * {@link paletteCommands} returns, so the three always agree.
 */

import type {
    Operator,
    OperatorContext,
    OperatorRegistry,
} from "@fangorn/plugins";

/**
 * Whether the palette lists `op` in this context: not opted out, available
 * (`poll`), and with inputs it can supply (resolvable `params`, or at least
 * one prompt choice).
 */
export function isPaletteListed(op: Operator, ctx: OperatorContext): boolean {
    if (op.palette === false) return false;
    if (op.poll && !op.poll(ctx)) return false;
    const entry = op.palette;
    if (entry?.prompt) return entry.prompt.choices(ctx).length > 0;
    if (entry?.params) return entry.params(ctx) !== null;
    return true;
}

/**
 * The shortcut the app binds for `op`, or undefined. A command that prompts
 * can't run from a key press alone, so its shortcut isn't bound and the
 * palette doesn't show it.
 */
export function boundShortcut(op: Operator): string | undefined {
    if (op.palette && op.palette.prompt) return undefined;
    return op.shortcut;
}

/** Params for a palette command that runs without a prompt. */
export function directParams(op: Operator, ctx: OperatorContext): unknown {
    if (op.palette && op.palette.params) return op.palette.params(ctx);
    return undefined;
}

/**
 * The palette's commands, in display order. With no query they are grouped
 * by category (categories in first-registration order); with a query they
 * are ranked by {@link OperatorRegistry.search}, exact label first.
 */
export function paletteCommands(
    operators: OperatorRegistry,
    ctx: OperatorContext,
    query: string,
): Operator[] {
    if (query.trim()) {
        return operators.search(query).filter((op) => isPaletteListed(op, ctx));
    }
    const byCategory = new Map<string, Operator[]>();
    for (const op of operators.list()) {
        if (!isPaletteListed(op, ctx)) continue;
        const list = byCategory.get(op.category);
        if (list) {
            list.push(op);
        } else {
            byCategory.set(op.category, [op]);
        }
    }
    return Array.from(byCategory.values()).flat();
}

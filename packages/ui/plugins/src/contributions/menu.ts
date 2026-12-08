/**
 * Menu contribution — plugins add items to context menus, header menus, etc.
 */

import type { ComponentType } from "react";
import type { OperatorContext } from "../operator";

export interface MenuContribution {
    /** Unique menu item ID. */
    id: string;

    /** Display label. */
    label: string;

    /** Parent menu identifier, e.g. "viewport.context", "header.file". */
    parent: string;

    /** Operator ID to invoke when clicked. */
    operator: string;

    /** Optional operator params to pass when invoked. */
    operatorParams?: unknown;

    /** Conditional visibility. */
    when?: (ctx: OperatorContext) => boolean;

    /** Optional icon. */
    icon?: ComponentType;

    /** Sort order within the menu. Lower = first. */
    order?: number;

    /** Keyboard shortcut hint displayed in the menu. */
    shortcutHint?: string;
}

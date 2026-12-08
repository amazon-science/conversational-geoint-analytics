/**
 * Panel contribution — plugins register sidebar panels, toolbar items, etc.
 */

import type { ComponentType } from "react";
import type { OperatorContext } from "../operator";

export interface PanelProps {
    pluginId: string;
}

export interface PanelContribution {
    /** Unique panel ID. */
    id: string;

    /** Display label. */
    label: string;

    /** Where this panel appears. */
    placement: "sidebar" | "viewport-header" | "properties" | "toolbar";

    /** The panel component. */
    component: ComponentType<PanelProps>;

    /** Conditional visibility — return false to hide. */
    when?: (ctx: OperatorContext) => boolean;

    /** Optional icon for the panel tab/button. */
    icon?: ComponentType;

    /** Sort order within the placement group. Lower = first. */
    order?: number;
}

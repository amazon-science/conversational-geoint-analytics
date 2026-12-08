/**
 * Viewport contribution — plugins register new viewport types.
 */

import type { ComponentType } from "react";

export interface ViewportProps {
    id: string;
    state?: Record<string, unknown>;
}

export interface DataRequirements {
    datasets?: boolean;
    streaming?: boolean;
    selection?: boolean;
    focus?: boolean;
    temporalRange?: boolean;
    layerVisibility?: boolean;
    spatial?: boolean;
    temporal?: boolean;
}

/**
 * Which surface a viewport belongs to.
 *
 * This mirrors the platform's two authorization axes rather than inventing a
 * third idea. A workspace administrator manages one workspace — its members,
 * its data — and that is `"workspace"`. A system administrator operates the
 * platform every workspace shares, and that is `"platform"`.
 *
 * Declaring it on the contribution is what keeps viewport placement and gate
 * placement from drifting: a surface whose blast radius is the whole platform
 * cannot end up somewhere a workspace member can reach, because the registry
 * hands each shell only its own scope.
 *
 * It also means the admin surface needs no denylist. Chat is not "excluded"
 * from platform administration; it is simply workspace-scoped and therefore
 * never in that registry.
 */
export type ViewportScope = "workspace" | "platform";

export interface ViewportContribution {
    /** Viewport type key, e.g. "map", "custom-chart". Extends the ViewportType union. */
    type: string;

    /** Human-readable label for viewport selector menus. */
    label: string;

    /**
     * Which shell offers this viewport. Defaults to `"workspace"`, so an
     * existing contribution keeps its current home and only a deliberately
     * platform-scoped surface has to say so.
     */
    scope?: ViewportScope;

    /** Optional icon component for the viewport header. */
    icon?: ComponentType;

    /**
     * The viewport component, or a lazy loader returning it.
     * Lazy loaders enable code-splitting.
     */
    component:
        | ComponentType<ViewportProps>
        | (() => Promise<{ default: ComponentType<ViewportProps> }>);

    /** What data this viewport needs — helps the framework optimize loading. */
    dataRequirements?: DataRequirements;
}

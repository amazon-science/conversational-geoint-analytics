/**
 * Event renderer contribution — plugins register renderers for streaming event types.
 */

import type { ComponentType, ReactNode } from "react";
import type { StreamingEvent } from "@fangorn/core";

export interface EventRendererProps<
    T extends StreamingEvent = StreamingEvent,
> {
    event: T;
    events?: T[];
    isLatest?: boolean;
    className?: string;
    onAction?: (action: string, payload?: unknown) => void;
    children?: ReactNode;
    isGrouped?: boolean;
}

export interface EventRendererContribution {
    /** The event type this renderer handles, e.g. "content", "tool_call". */
    eventType: string;

    /** The renderer component. */
    component: ComponentType<EventRendererProps>;

    /** Higher priority overrides built-in renderers. Default: 0. */
    priority?: number;
}

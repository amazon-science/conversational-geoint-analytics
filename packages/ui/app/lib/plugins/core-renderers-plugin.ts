"use client";

/**
 * Core Renderers Plugin — registers all built-in event renderers.
 *
 * Built-in renderers are explicit plugin contributions; third-party plugins
 * register custom renderers the exact same way.
 */

import type { PluginManifest, EventRendererContribution } from "@fangorn/plugins";
import type { ComponentType } from "react";
import { ContentEventRenderer } from "@/components/chat/event-renderers/content-event-renderer";
import { ReasoningEventRenderer } from "@/components/chat/event-renderers/reasoning-event-renderer";
import { ResponseStartEventRenderer } from "@/components/chat/event-renderers/response-start-event-renderer";
import { ResponseEndEventRenderer } from "@/components/chat/event-renderers/response-end-event-renderer";
import { StatusEventRenderer } from "@/components/chat/event-renderers/status-event-renderer";
import { ErrorEventRenderer } from "@/components/chat/event-renderers/error-event-renderer";
import ToolActivityEventRenderer from "@/components/chat/event-renderers/tool-activity-event-renderer";
import { MetadataEventRenderer } from "@/components/chat/event-renderers/metadata-event-renderer";
import { DocumentEventRenderer } from "@/components/chat/event-renderers/document-event-renderer";
import { CitationEventRenderer } from "@/components/chat/event-renderers/citation-event-renderer";
import { ArtifactEventRenderer } from "@/components/chat/event-renderers/artifact-event-renderer";
import { UIActionEventRenderer } from "@/components/chat/event-renderers/ui-action-event-renderer";

// Each built-in renderer is typed for the specific event it handles
// (e.g. EventRendererProps<MetadataEvent>), but the registry stores every
// renderer under the broad ComponentType<EventRendererProps<StreamingEvent>>
// contract and dispatches strictly by eventType at runtime — a renderer only
// ever receives the event type it was registered for. TypeScript can't infer
// that runtime guarantee (generic props are contravariant), so we widen at the
// registration boundary. This mirrors the same cast already used in
// components/providers/registry-provider.tsx. The alternative — loosening the
// shared EventRendererProps generic — would erase per-renderer event typing.
const asEventRenderer = (
    component: ComponentType<never>,
): EventRendererContribution["component"] =>
    component as EventRendererContribution["component"];

const eventRenderers: EventRendererContribution[] = [
    { eventType: "content", component: asEventRenderer(ContentEventRenderer) },
    { eventType: "reasoning", component: asEventRenderer(ReasoningEventRenderer) },
    { eventType: "response_start", component: asEventRenderer(ResponseStartEventRenderer) },
    { eventType: "response_end", component: asEventRenderer(ResponseEndEventRenderer) },
    { eventType: "status", component: asEventRenderer(StatusEventRenderer) },
    { eventType: "error", component: asEventRenderer(ErrorEventRenderer) },
    // tool_call / tool_return have NO per-event renderers by design: the
    // event stream pairs every call+return (synthesizing an activity for
    // orphaned returns) into tool_activity before rendering. Registering
    // renderers for them would resurrect the legacy split-card path.
    { eventType: "tool_activity", component: asEventRenderer(ToolActivityEventRenderer) },
    { eventType: "metadata", component: asEventRenderer(MetadataEventRenderer) },
    { eventType: "document", component: asEventRenderer(DocumentEventRenderer) },
    { eventType: "citation", component: asEventRenderer(CitationEventRenderer) },
    { eventType: "artifact", component: asEventRenderer(ArtifactEventRenderer) },
    { eventType: "ui_action", component: asEventRenderer(UIActionEventRenderer) },
];

export const coreRenderersPlugin: PluginManifest = {
    id: "fangorn.core.renderers",
    name: "Core Event Renderers",
    version: "1.0.0",
    author: "Fangorn",
    description: "Built-in event renderers for streaming chat events.",
    contributions: {
        eventRenderers,
    },
    activate() {
        // Static contributions are registered automatically by the PluginRegistry.
    },
};

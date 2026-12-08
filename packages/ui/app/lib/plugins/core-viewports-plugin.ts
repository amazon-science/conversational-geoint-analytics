"use client";

/**
 * Core Viewports Plugin — registers all built-in viewport types.
 *
 * This dogfoods the plugin system: every built-in viewport is a plugin
 * contribution, proving the API is capable enough for first-party use.
 * Third-party plugins register viewports the exact same way.
 */

import type { PluginManifest, ViewportContribution } from "@fangorn/plugins";

const viewports: ViewportContribution[] = [
    {
        type: "chat",
        label: "Chat",
        component: () =>
            import("@/components/viewports/chat-viewport").then((m) => ({
                default: m.ChatViewport,
            })),
        dataRequirements: { streaming: true },
    },
    {
        type: "map",
        label: "Map",
        component: () =>
            import("@/components/viewports/map-viewport").then((m) => ({
                default: m.MapViewport,
            })),
        dataRequirements: { datasets: true, selection: true },
    },
    {
        type: "explorer",
        label: "Explorer",
        component: () =>
            import("@/components/viewports/data-table-viewport").then((m) => ({
                default: m.DataTableViewport,
            })),
        dataRequirements: { datasets: true, selection: true },
    },
    {
        type: "properties",
        label: "Properties",
        component: () =>
            import("@/components/viewports/properties-viewport").then((m) => ({
                default: m.PropertiesViewport,
            })),
        dataRequirements: { datasets: true, selection: true },
    },
    {
        type: "artifacts",
        label: "Artifacts",
        component: () =>
            import("@/components/viewports/artifacts-viewport").then((m) => ({
                default: m.ArtifactsViewport,
            })),
    },
    {
        type: "timeline",
        label: "Timeline",
        component: () =>
            import("@/components/viewports/timeline-viewport").then((m) => ({
                default: m.TimelineViewport,
            })),
        dataRequirements: { datasets: true, selection: true },
    },
    {
        type: "data-sources",
        label: "Data Sources",
        component: () =>
            import("@/components/viewports/data-sources-viewport").then((m) => ({
                default: m.DataSourcesViewport,
            })),
    },
    {
        type: "documents",
        label: "Document Upload",
        component: () =>
            import("@/components/viewports/documents-viewport").then((m) => ({
                default: m.DocumentsViewport,
            })),
    },
    {
        type: "plan",
        label: "Plans",
        component: () =>
            import("@/components/viewports/plan-viewport").then((m) => ({
                default: m.PlanViewport,
            })),
    },
    {
        type: "alerts",
        label: "Alerts",
        component: () =>
            import("@/components/viewports/alerts-viewport").then((m) => ({
                default: m.AlertsViewport,
            })),
    },
    {
        // Platform administration. Scoped, not gated by a denylist elsewhere:
        // this appears only in the /admin pane's registry, so the workspace
        // shell can never offer it and the admin pane never offers chat.
        //
        // Same component as `data-sources` on purpose. An analyst exploring the
        // registry and an operator curating it want the same view; what differs
        // is which facets and actions their capabilities unlock, which the
        // explorer already derives per caller. Two components would drift.
        type: "mcp-registry",
        label: "MCP Registry",
        scope: "platform",
        component: () =>
            import("@/components/mcp/server-explorer").then((m) => ({
                default: m.ServerExplorerViewport,
            })),
    },
    {
        // Platform LLM policy — routing chain, governance, discovery, audit.
        // Platform-scoped: one routing policy governs every tenant, so this
        // belongs to the /admin pane's registry, never the workspace shell.
        type: "llm-control",
        label: "LLM Control",
        scope: "platform",
        component: () =>
            import("@/components/llm/llm-control").then((m) => ({
                default: m.LLMControlViewport,
            })),
    },
    {
        type: "skills",
        label: "Skills",
        scope: "platform",
        component: () =>
            import("@/components/agent-context/skills-control").then((m) => ({
                default: m.SkillsControlViewport,
            })),
    },
    {
        type: "context-blocks",
        label: "Context",
        scope: "platform",
        component: () =>
            import("@/components/agent-context/context-control").then((m) => ({
                default: m.ContextControlViewport,
            })),
    },
    {
        type: "system-prompt",
        label: "System Prompt",
        scope: "platform",
        component: () =>
            import("@/components/agent-context/system-prompt-control").then(
                (m) => ({ default: m.SystemPromptControlViewport }),
            ),
    },
    {
        // Workspace administration — one workspace's membership. Stays
        // workspace-scoped: it gates its own writes on workspace ownership, not
        // on the platform role.
        type: "members",
        label: "Members",
        component: () =>
            import("@/components/viewports/members-viewport").then((m) => ({
                default: m.MembersViewport,
            })),
    },
    {
        // The skills this workspace's agent is offered. Workspace-scoped: it
        // gates its own writes on the caller's `manage` scope in this
        // workspace (`can_manage`), not on the platform role. Distinct from the
        // platform-scoped `skills` type, the /admin catalogue.
        type: "workspace-skills",
        label: "Skills",
        component: () =>
            import("@/components/agent-context/workspace-skills").then((m) => ({
                default: m.WorkspaceSkillsViewport,
            })),
    },
    {
        type: "iframe",
        label: "iFrame",
        component: () =>
            import("@/components/viewports/iframe-viewport").then((m) => ({
                default: m.IFrameViewport,
            })),
    },
    {
        type: "mlflow",
        label: "Experiments",
        component: () =>
            import("@/components/viewports/mlflow-viewport").then((m) => ({
                default: m.MLFlowViewport,
            })),
    },
    {
        // Platform infrastructure metrics. Platform-scoped, so only the /admin
        // pane's registry offers it; the gateway requires the platform-admin
        // role for the Grafana routes, so the server enforces the same boundary.
        type: "grafana",
        label: "System Metrics",
        scope: "platform",
        component: () =>
            import("@/components/viewports/grafana-viewport").then((m) => ({
                default: m.GrafanaViewport,
            })),
    },
    {
        type: "capabilities",
        label: "Capabilities",
        component: () =>
            import("@/components/viewports/capabilities-viewport").then((m) => ({
                default: m.CapabilitiesViewport,
            })),
    },
];

export const coreViewportsPlugin: PluginManifest = {
    id: "fangorn.core.viewports",
    name: "Core Viewports",
    version: "1.0.0",
    author: "Fangorn",
    description: "Built-in viewport types: chat, map, data table, timeline, and more.",
    contributions: {
        viewports,
    },
    activate() {
        // Static contributions are registered automatically by the PluginRegistry.
    },
};

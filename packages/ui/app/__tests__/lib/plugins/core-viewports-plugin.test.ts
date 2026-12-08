/**
 * CONTRACT (derived from @fangorn/plugins types and plugin-registry-provider usage):
 *
 * `coreViewportsPlugin` is a PluginManifest that the PluginRegistryProvider
 * registers at startup. Its observable contract:
 *
 * 1. Identity: stable id "fangorn.core.viewports", a non-empty name/version/
 *    author, so the registry can key and display it.
 * 2. `contributions.viewports` is a ViewportContribution[] containing every
 *    built-in viewport type exactly once:
 *    chat, map, explorer, properties, artifacts, timeline, data-sources,
 *    plan, alerts, mcp-registry, llm-control, skills, context-blocks,
 *    system-prompt,
 *    members, workspace-skills, iframe, mlflow, grafana, capabilities.
 * 3. Each contribution has a non-empty human-readable `label`.
 * 4. Each `component` is a lazy loader: calling it returns a Promise resolving
 *    to `{ default: <the correct viewport component for that type> }` —
 *    i.e. "chat" must load ChatViewport from chat-viewport, "map" must load
 *    MapViewport from map-viewport, etc. A wrong module or wrong named export
 *    would render the wrong viewport in the workspace grid.
 * 5. dataRequirements advertise data needs so the framework can optimize
 *    loading: chat needs streaming; map/explorer/properties/timeline need
 *    datasets + selection; artifacts/data-sources/plan/alerts/members/
 *    workspace-skills/iframe/mlflow/grafana/capabilities declare none.
 * 6. `activate()` is callable without throwing (static contributions only).
 */

// Mock the (heavy) viewport component modules at the components boundary so
// the lazy loaders resolve without dragging deck.gl/maplibre into jsdom.
// Each mock exposes a uniquely identifiable marker per named export.
const marker = (name: string) => {
    const fn = () => null;
    Object.defineProperty(fn, "displayName", { value: name });
    return fn;
};

jest.mock("@/components/viewports/chat-viewport", () => ({
    ChatViewport: marker("ChatViewport"),
}));
jest.mock("@/components/viewports/map-viewport", () => ({
    MapViewport: marker("MapViewport"),
}));
jest.mock("@/components/viewports/data-table-viewport", () => ({
    DataTableViewport: marker("DataTableViewport"),
}));
jest.mock("@/components/viewports/properties-viewport", () => ({
    PropertiesViewport: marker("PropertiesViewport"),
}));
jest.mock("@/components/viewports/artifacts-viewport", () => ({
    ArtifactsViewport: marker("ArtifactsViewport"),
}));
jest.mock("@/components/viewports/timeline-viewport", () => ({
    TimelineViewport: marker("TimelineViewport"),
}));
jest.mock("@/components/viewports/data-sources-viewport", () => ({
    DataSourcesViewport: marker("DataSourcesViewport"),
}));
jest.mock("@/components/viewports/plan-viewport", () => ({
    PlanViewport: marker("PlanViewport"),
}));
jest.mock("@/components/viewports/alerts-viewport", () => ({
    AlertsViewport: marker("AlertsViewport"),
}));
jest.mock("@/components/viewports/members-viewport", () => ({
    MembersViewport: marker("MembersViewport"),
}));
jest.mock("@/components/viewports/iframe-viewport", () => ({
    IFrameViewport: marker("IFrameViewport"),
}));
jest.mock("@/components/viewports/mlflow-viewport", () => ({
    MLFlowViewport: marker("MLFlowViewport"),
}));
jest.mock("@/components/viewports/grafana-viewport", () => ({
    GrafanaViewport: marker("GrafanaViewport"),
}));
jest.mock("@/components/viewports/capabilities-viewport", () => ({
    CapabilitiesViewport: marker("CapabilitiesViewport"),
}));

import { coreViewportsPlugin } from "@/lib/plugins/core-viewports-plugin";
import type { ViewportContribution } from "@fangorn/plugins";

/** type → [module path, named export] the lazy loader must resolve. */
// The mcp-registry loader reaches usePermissions -> useUserProfile ->
// @/hooks/auth -> better-auth, whose ESM build jest cannot transform. Stub that
// boundary; this file asserts wiring, not auth behaviour.
jest.mock("@/hooks/auth", () => ({
    useAuth: () => ({
        user: null,
        isAuthenticated: false,
        isLoading: false,
        logout: jest.fn(),
    }),
}));

const expectedComponentSources: Record<string, [string, string]> = {
    chat: ["@/components/viewports/chat-viewport", "ChatViewport"],
    map: ["@/components/viewports/map-viewport", "MapViewport"],
    explorer: ["@/components/viewports/data-table-viewport", "DataTableViewport"],
    properties: [
        "@/components/viewports/properties-viewport",
        "PropertiesViewport",
    ],
    artifacts: ["@/components/viewports/artifacts-viewport", "ArtifactsViewport"],
    timeline: ["@/components/viewports/timeline-viewport", "TimelineViewport"],
    "data-sources": [
        "@/components/viewports/data-sources-viewport",
        "DataSourcesViewport",
    ],
    documents: [
        "@/components/viewports/documents-viewport",
        "DocumentsViewport",
    ],
    plan: ["@/components/viewports/plan-viewport", "PlanViewport"],
    alerts: ["@/components/viewports/alerts-viewport", "AlertsViewport"],
    // Platform-scoped: the /admin pane's registry, not the workspace shell's.
    // Same component as data-sources — one explorer, two homes, differing by
    // which facets the caller's capabilities unlock.
    "mcp-registry": ["@/components/mcp/server-explorer", "ServerExplorerViewport"],
    // Platform-scoped like mcp-registry: the /admin pane's registry only.
    "llm-control": ["@/components/llm/llm-control", "LLMControlViewport"],
    skills: ["@/components/agent-context/skills-control", "SkillsControlViewport"],
    "context-blocks": [
        "@/components/agent-context/context-control",
        "ContextControlViewport",
    ],
    "system-prompt": [
        "@/components/agent-context/system-prompt-control",
        "SystemPromptControlViewport",
    ],
    members: ["@/components/viewports/members-viewport", "MembersViewport"],
    // Workspace-scoped: the same skill catalogue seen from one workspace, with
    // writes gated on that workspace's `manage` scope.
    "workspace-skills": [
        "@/components/agent-context/workspace-skills",
        "WorkspaceSkillsViewport",
    ],
    iframe: ["@/components/viewports/iframe-viewport", "IFrameViewport"],
    mlflow: ["@/components/viewports/mlflow-viewport", "MLFlowViewport"],
    grafana: ["@/components/viewports/grafana-viewport", "GrafanaViewport"],
    capabilities: ["@/components/viewports/capabilities-viewport", "CapabilitiesViewport"],
};

function getViewports(): ViewportContribution[] {
    const viewports = coreViewportsPlugin.contributions?.viewports;
    if (!viewports) {
        throw new Error("coreViewportsPlugin has no viewport contributions");
    }
    return viewports;
}

function byType(type: string): ViewportContribution {
    const found = getViewports().find((v) => v.type === type);
    if (!found) {
        throw new Error(`No viewport contribution of type "${type}"`);
    }
    return found;
}

describe("coreViewportsPlugin manifest", () => {
    it("has a stable registry identity", () => {
        expect(coreViewportsPlugin.id).toBe("fangorn.core.viewports");
        expect(coreViewportsPlugin.name).toBe("Core Viewports");
        expect(coreViewportsPlugin.version).toBe("1.0.0");
        expect(coreViewportsPlugin.author).toBe("Fangorn");
    });

    it("contributes every built-in viewport type exactly once", () => {
        const types = getViewports().map((v) => v.type);
        expect([...types].sort()).toEqual(
            Object.keys(expectedComponentSources).sort()
        );
        expect(new Set(types).size).toBe(types.length);
    });

    it("gives every contribution a non-empty label", () => {
        for (const v of getViewports()) {
            expect(typeof v.label).toBe("string");
            expect(v.label.length).toBeGreaterThan(0);
        }
    });

    it("labels key viewports for the selector menu", () => {
        expect(byType("chat").label).toBe("Chat");
        expect(byType("map").label).toBe("Map");
        expect(byType("explorer").label).toBe("Explorer");
        expect(byType("mlflow").label).toBe("Experiments");
        expect(byType("grafana").label).toBe("System Metrics");
        expect(byType("capabilities").label).toBe("Capabilities");
        expect(byType("workspace-skills").label).toBe("Skills");
    });

    it("activate() runs without throwing", () => {
        expect(() => coreViewportsPlugin.activate?.()).not.toThrow();
    });

    it("scopes platform surfaces to the platform registry", () => {
        // The scope is the access boundary the UI relies on: platform-scoped
        // types appear only in the /admin pane's registry, never in the
        // workspace shell's type switcher.
        expect(byType("grafana").scope).toBe("platform");
        expect(byType("mcp-registry").scope).toBe("platform");
        expect(byType("llm-control").scope).toBe("platform");
        expect(byType("skills").scope).toBe("platform");
        expect(byType("context-blocks").scope).toBe("platform");
        expect(byType("system-prompt").scope).toBe("platform");
    });

    it("leaves workspace viewports unscoped (default workspace scope)", () => {
        for (const type of [
            "chat",
            "map",
            "explorer",
            "members",
            "workspace-skills",
            "mlflow",
        ]) {
            expect(byType(type).scope).toBeUndefined();
        }
    });
});

describe("coreViewportsPlugin lazy component loaders", () => {
    it.each(Object.entries(expectedComponentSources))(
        "'%s' loader resolves the correct viewport component",
        async (type, [modulePath, exportName]) => {
            const contribution = byType(type);
            expect(typeof contribution.component).toBe("function");

            const loader = contribution.component as () => Promise<{
                default: unknown;
            }>;
            const loaded = await loader();


            const expected = require(modulePath)[exportName];
            expect(expected).toBeDefined();
            expect(loaded.default).toBe(expected);
        }
    );
});

describe("coreViewportsPlugin data requirements", () => {
    it("chat requires streaming (and nothing else)", () => {
        expect(byType("chat").dataRequirements).toEqual({ streaming: true });
    });

    it.each(["map", "explorer", "properties", "timeline"])(
        "'%s' requires datasets and selection",
        (type) => {
            expect(byType(type).dataRequirements).toEqual({
                datasets: true,
                selection: true,
            });
        }
    );

    it.each([
        "artifacts",
        "data-sources",
        "plan",
        "alerts",
        "llm-control",
        "skills",
        "context-blocks",
        "system-prompt",
        "members",
        "workspace-skills",
        "iframe",
        "mlflow",
        "grafana",
        "capabilities",
    ])("'%s' declares no data requirements", (type) => {
        expect(byType(type).dataRequirements).toBeUndefined();
    });
});

import { describe, it, expect } from "vitest";
import {
    VIEWPORT_LABELS,
    PRESET_LAYOUTS,
    type LayoutNode,
} from "../../src/types/viewport.js";

/**
 * Contract: viewport.ts exports two pure-data constants.
 *
 * VIEWPORT_LABELS maps every built-in viewport type id to the human-readable
 * label the tab UI renders. Every built-in ViewportType must have a
 * non-empty label; several labels intentionally differ from a mere
 * capitalization of the id (mlflow→"Experiments",
 * grafana→"System Metrics", capabilities→"Capabilities").
 *
 * PRESET_LAYOUTS provides the named starter layouts (analysis, briefing,
 * builder). Each preset must be a structurally valid LayoutNode tree:
 *   - split nodes have exactly two children and a ratio in (0, 1);
 *   - viewport nodes reference a known viewport type;
 *   - node ids are unique within a preset (they key React rendering and
 *     layout mutations);
 *   - every preset includes at least one map and one chat surface... except
 *     where the layout intentionally omits chat — all three presets here
 *     include a chat or plan-driven surface as specified below.
 */

const BUILT_IN_VIEWPORTS = [
    "chat",
    "map",
    "explorer",
    "properties",
    "artifacts",
    "timeline",
    "code-sandbox",
    "data-sources",
    "documents",
    // Platform-administration scope — offered only by the /admin pane, which is
    // why it needs a label like any other type even though the workspace shell
    // never shows it.
    "mcp-registry",
    "plan",
    "alerts",
    "settings",
    "iframe",
    "mlflow",
    "grafana",
    "capabilities",
];

function collectNodes(node: LayoutNode): LayoutNode[] {
    if (node.type === "split") {
        return [node, ...node.children.flatMap(collectNodes)];
    }
    return [node];
}

describe("VIEWPORT_LABELS", () => {
    it("labels every built-in viewport type with a non-empty string", () => {
        expect(Object.keys(VIEWPORT_LABELS).sort()).toEqual(
            [...BUILT_IN_VIEWPORTS].sort(),
        );
        for (const label of Object.values(VIEWPORT_LABELS)) {
            expect(typeof label).toBe("string");
            expect(label.trim().length).toBeGreaterThan(0);
        }
    });

    it("labels the chat viewport as Chat (the 'Agent' name is reserved for a future agent-builder viewport)", () => {
        expect(VIEWPORT_LABELS["chat"]).toBe("Chat");
    });

    it("uses domain labels that differ from the raw viewport id", () => {
        expect(VIEWPORT_LABELS["mlflow"]).toBe("Experiments");
        expect(VIEWPORT_LABELS["grafana"]).toBe("System Metrics");
        expect(VIEWPORT_LABELS["capabilities"]).toBe("Capabilities");
        expect(VIEWPORT_LABELS["plan"]).toBe("Plans");
    });

    it("labels simple viewports with their capitalized names", () => {
        expect(VIEWPORT_LABELS["map"]).toBe("Map");
        expect(VIEWPORT_LABELS["explorer"]).toBe("Explorer");
        expect(VIEWPORT_LABELS["code-sandbox"]).toBe("Code Sandbox");
        expect(VIEWPORT_LABELS["data-sources"]).toBe("Data Sources");
    });
});

describe("PRESET_LAYOUTS", () => {
    it("exposes the analysis, briefing and builder presets", () => {
        expect(Object.keys(PRESET_LAYOUTS).sort()).toEqual([
            "analysis",
            "briefing",
            "builder",
        ]);
    });

    it.each(Object.entries(PRESET_LAYOUTS))(
        "%s preset is a structurally valid layout tree",
        (_name, root) => {
            const nodes = collectNodes(root);
            for (const node of nodes) {
                if (node.type === "split") {
                    expect(node.children).toHaveLength(2);
                    expect(node.ratio).toBeGreaterThan(0);
                    expect(node.ratio).toBeLessThan(1);
                    expect(["horizontal", "vertical"]).toContain(
                        node.direction,
                    );
                } else {
                    expect(node.type).toBe("viewport");
                    expect(BUILT_IN_VIEWPORTS).toContain(node.viewport);
                }
                expect(node.id.length).toBeGreaterThan(0);
            }
        },
    );

    it.each(Object.entries(PRESET_LAYOUTS))(
        "%s preset has unique node ids",
        (_name, root) => {
            const ids = collectNodes(root).map((n) => n.id);
            expect(new Set(ids).size).toBe(ids.length);
        },
    );

    it.each(Object.entries(PRESET_LAYOUTS))(
        "%s preset root is a horizontal split",
        (_name, root) => {
            expect(root.type).toBe("split");
            if (root.type === "split") {
                expect(root.id).toBe("root");
                expect(root.direction).toBe("horizontal");
            }
        },
    );

    it("analysis preset shows map+explorer on the left, chat+explorer on the right", () => {
        const viewports = collectNodes(PRESET_LAYOUTS["analysis"])
            .filter((n) => n.type === "viewport")
            .map((n) => (n.type === "viewport" ? n.viewport : ""));
        expect(viewports).toEqual(["map", "explorer", "chat", "explorer"]);
    });

    it("briefing preset pairs a map/explorer column with a full-height chat", () => {
        const root = PRESET_LAYOUTS["briefing"];
        expect(root.type).toBe("split");
        if (root.type !== "split") return;
        // Right child is a bare chat viewport (not nested in a split).
        const [left, right] = root.children;
        expect(right).toEqual({
            type: "viewport",
            id: "chat",
            viewport: "chat",
        });
        const leftViewports = collectNodes(left)
            .filter((n) => n.type === "viewport")
            .map((n) => (n.type === "viewport" ? n.viewport : ""));
        expect(leftViewports).toEqual(["map", "explorer"]);
    });

    it("builder preset is plan-centric — plan+map left, properties+explorer right", () => {
        const viewports = collectNodes(PRESET_LAYOUTS["builder"])
            .filter((n) => n.type === "viewport")
            .map((n) => (n.type === "viewport" ? n.viewport : ""));
        expect(viewports).toEqual(["plan", "map", "properties", "explorer"]);
    });

    it("analysis and builder weight the left pane wider than the right", () => {
        const analysis = PRESET_LAYOUTS["analysis"];
        const builder = PRESET_LAYOUTS["builder"];
        if (analysis.type === "split") {
            expect(analysis.ratio).toBeGreaterThan(0.5);
        }
        if (builder.type === "split") {
            expect(builder.ratio).toBeGreaterThan(0.5);
        }
        const briefing = PRESET_LAYOUTS["briefing"];
        if (briefing.type === "split") {
            expect(briefing.ratio).toBe(0.5);
        }
    });
});

/**
 * Viewport and layout types (pure data — no React dependency).
 */

export type ViewportType =
    | "chat"
    | "map"
    | "explorer"
    | "properties"
    | "artifacts"
    | "timeline"
    | "code-sandbox"
    | "data-sources"
    | "documents"
    | "mcp-registry"
    | "plan"
    | "alerts"
    | "settings"
    | "iframe"
    | "mlflow"
    | "grafana"
    | "capabilities"
    | (string & {}); // Allow plugin-registered viewport types

export type SplitDirection = "horizontal" | "vertical";

/**
 * One dataset layer on a map viewport. Array order = render order (index 0
 * is drawn first, at the bottom).
 *
 * Every field after `style` is optional so layouts saved before they existed
 * keep loading unchanged: an absent field means the default (visible, the
 * automatic palette color by position, the style's own opacity/size, no label).
 */
export interface MapLayerV1 {
    datasetId: string;
    /** `"points" | "heatmap" | "boundaries"`, optionally with `:<weight>` or `:color=<field>`. */
    style: string;
    /** `false` hides the layer without removing it. Absent = visible. */
    visible?: boolean;
    /** Layer color as `#rrggbb`. Absent = automatic color by position. */
    color?: string;
    /** 0 (clear) to 1 (solid). Absent = 1. */
    opacity?: number;
    /** Line width and point radius in pixels (1-20). Absent = the style default. */
    width?: number;
    /** Column drawn as a text label on each feature. Absent = no labels. */
    labelField?: string;
}

/** Persisted camera for a map viewport ([lon, lat] X/Y order). */
export interface MapCameraV1 {
    longitude: number;
    latitude: number;
    zoom: number;
    pitch?: number;
    bearing?: number;
}

/**
 * Versioned per-map presentation state (#492), stored under a map
 * node's `LayoutNode.state.mapState`. Only object IDs and presentation
 * settings are persisted — never rows, GeoJSON, or Arrow buffers.
 */
export interface MapViewportStateV1 {
    schemaVersion: 1;
    layers: MapLayerV1[];
    camera: MapCameraV1;
}

export type LayoutNode =
    | {
          type: "viewport";
          id: string;
          viewport: ViewportType;
          state?: Record<string, unknown>;
      }
    | {
          type: "split";
          id: string;
          direction: SplitDirection;
          ratio: number;
          children: [LayoutNode, LayoutNode];
      };

export const VIEWPORT_LABELS: Record<string, string> = {
    // "Agent" is reserved for a future agent-builder viewport — the chat
    // pane is a conversation surface, not agent management.
    chat: "Chat",
    map: "Map",
    explorer: "Explorer",
    properties: "Properties",
    artifacts: "Artifacts",
    timeline: "Timeline",
    "code-sandbox": "Code Sandbox",
    "data-sources": "Data Sources",
    documents: "Document Upload",
    "mcp-registry": "MCP Registry",
    plan: "Plans",
    alerts: "Alerts",
    settings: "Settings",
    iframe: "iFrame",
    mlflow: "Experiments",
    grafana: "System Metrics",
    capabilities: "Capabilities",
};

export const PRESET_LAYOUTS: Record<string, LayoutNode> = {
    analysis: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.65,
        children: [
            {
                type: "split",
                id: "left",
                direction: "vertical",
                ratio: 0.6,
                children: [
                    { type: "viewport", id: "map", viewport: "map" },
                    {
                        type: "viewport",
                        id: "table",
                        viewport: "explorer",
                    },
                ],
            },
            {
                type: "split",
                id: "right",
                direction: "vertical",
                ratio: 0.5,
                children: [
                    { type: "viewport", id: "chat", viewport: "chat" },
                    {
                        type: "viewport",
                        id: "explorer",
                        viewport: "explorer",
                    },
                ],
            },
        ],
    },
    briefing: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
            {
                type: "split",
                id: "left",
                direction: "vertical",
                ratio: 0.6,
                children: [
                    { type: "viewport", id: "map", viewport: "map" },
                    {
                        type: "viewport",
                        id: "explorer",
                        viewport: "explorer",
                    },
                ],
            },
            { type: "viewport", id: "chat", viewport: "chat" },
        ],
    },
    builder: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.7,
        children: [
            {
                type: "split",
                id: "left",
                direction: "vertical",
                ratio: 0.6,
                children: [
                    {
                        type: "viewport",
                        id: "plan",
                        viewport: "plan",
                    },
                    { type: "viewport", id: "map", viewport: "map" },
                ],
            },
            {
                type: "split",
                id: "right",
                direction: "vertical",
                ratio: 0.5,
                children: [
                    {
                        type: "viewport",
                        id: "properties",
                        viewport: "properties",
                    },
                    {
                        type: "viewport",
                        id: "explorer",
                        viewport: "explorer",
                    },
                ],
            },
        ],
    },
};

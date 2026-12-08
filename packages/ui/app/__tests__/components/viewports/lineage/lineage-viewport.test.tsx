/**
 * Contract under test: components/viewports/lineage/lineage-viewport.tsx
 *
 * LineageViewport({ id, state }) renders a dataset lineage graph:
 *  - Reads the dataset id from state.datasetId; when absent it renders the
 *    "No dataset selected" empty state and does NOT fetch.
 *  - Fetches lineage via useDatasetLineage(datasetId) and renders, in order
 *    of precedence: a loading state ("Loading lineage...") while the query is
 *    in flight, an error state ("Failed to load lineage") on failure, and a
 *    "No lineage data available" state when the response has no nodes.
 *  - On success it lays out the response with a top-to-bottom (TB) dagre
 *    layout and renders a GraphContainer whose nodes use the lineage node
 *    components: "dataset" nodes render LineageDatasetNode, "invocation"
 *    nodes render LineageInvocationNode. Response edges {source, target}
 *    become graph edges connecting the same node ids.
 */
import React from "react";
import { render, screen, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import type { LineageGraphResponse } from "@fangorn/core";

// jsdom does not provide structuredClone, which @dagrejs/dagre (the real
// layout engine used by the component) requires.
if (typeof globalThis.structuredClone !== "function") {
    globalThis.structuredClone = (value: unknown) =>
        JSON.parse(JSON.stringify(value));
}

// Boundary mock: the data-fetching hook (react-query + SDK network client).
const mockUseDatasetLineage = jest.fn();
jest.mock("@/hooks/use-dataset-lineage", () => ({
    useDatasetLineage: (...args: unknown[]) => mockUseDatasetLineage(...args),
}));

// Boundary mock: @xyflow/react is a canvas/measurement-heavy browser library
// that cannot lay itself out in jsdom. The mock ReactFlow renders each node
// through the REAL node component registered in nodeTypes, so the actual
// lineage node components are exercised end-to-end.
jest.mock("@xyflow/react", () => {
    const ReactLib = require("react");
    const captured: { props: Record<string, unknown> | null } = { props: null };
    function ReactFlow(props: {
        nodes: { id: string; type: string; data: Record<string, unknown> }[];
        nodeTypes: Record<string, React.ComponentType<{ data: unknown }>>;
        children?: React.ReactNode;
    }) {
        captured.props = props as unknown as Record<string, unknown>;
        return ReactLib.createElement(
            "div",
            { "data-testid": "react-flow" },
            props.nodes.map((n) => {
                const Comp = props.nodeTypes[n.type];
                return Comp
                    ? ReactLib.createElement(
                          "div",
                          { key: n.id, "data-testid": `flow-node-${n.type}` },
                          ReactLib.createElement(Comp, { data: n.data }),
                      )
                    : null;
            }),
            props.children,
        );
    }
    return {
        __captured: captured,
        ReactFlow,
        ReactFlowProvider: ({ children }: { children: React.ReactNode }) =>
            children,
        Controls: () => null,
        Background: () => null,
        BackgroundVariant: { Dots: "dots" },
        Position: { Top: "top", Bottom: "bottom", Left: "left", Right: "right" },
        Handle: ({ type, position }: { type: string; position: string }) =>
            ReactLib.createElement("div", {
                "data-testid": `handle-${type}`,
                "data-position": position,
            }),
        useNodeId: () => null,
        useReactFlow: () => ({ getNode: () => undefined }),
        BaseEdge: () => null,
        EdgeLabelRenderer: ({ children }: { children: React.ReactNode }) =>
            children,
        getSmoothStepPath: () => ["M0 0", 0, 0],
    };
});

import { LineageViewport } from "@/components/viewports/lineage/lineage-viewport";

const xyflowMock = jest.requireMock("@xyflow/react") as {
    __captured: { props: Record<string, unknown> | null };
};

function hookResult(overrides: {
    data?: LineageGraphResponse | undefined;
    isLoading?: boolean;
    error?: Error | null;
}) {
    return {
        data: overrides.data,
        isLoading: overrides.isLoading ?? false,
        error: overrides.error ?? null,
    };
}

const lineageResponse: LineageGraphResponse = {
    root_id: "ds-root",
    nodes: [
        {
            id: "ds-root",
            type: "dataset",
            label: "Vessel Tracks",
            status: "complete",
            is_spatial: true,
        },
        {
            id: "inv-1",
            type: "invocation",
            label: "Spatial Join",
            server_id: "roots-geospatial-geoprocessing",
        },
        {
            id: "ds-out",
            type: "dataset",
            label: "Joined Output",
            status: "pending",
        },
    ],
    edges: [
        { source: "ds-root", target: "inv-1" },
        { source: "inv-1", target: "ds-out" },
    ],
} as LineageGraphResponse;

beforeEach(() => {
    jest.clearAllMocks();
    xyflowMock.__captured.props = null;
    mockUseDatasetLineage.mockReturnValue(hookResult({ data: undefined }));
});

describe("LineageViewport", () => {
    it("shows the empty state when no dataset id is provided", () => {
        render(<LineageViewport id="lv-1" state={{}} />);
        expect(screen.getByText("No dataset selected")).toBeInTheDocument();
        expect(screen.queryByTestId("react-flow")).not.toBeInTheDocument();
        // still calls the hook (hooks cannot be conditional) but with null id
        expect(mockUseDatasetLineage).toHaveBeenCalledWith(null);
    });

    it("treats a missing state object as no dataset selected", () => {
        render(<LineageViewport id="lv-1" />);
        expect(screen.getByText("No dataset selected")).toBeInTheDocument();
    });

    it("shows the loading state while lineage is being fetched", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({ data: undefined, isLoading: true }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);
        expect(mockUseDatasetLineage).toHaveBeenCalledWith("ds-root");
        expect(screen.getByText("Loading lineage...")).toBeInTheDocument();
        expect(screen.queryByTestId("react-flow")).not.toBeInTheDocument();
    });

    it("shows the error state when the fetch fails", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({ data: undefined, error: new Error("boom") }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);
        expect(screen.getByText("Failed to load lineage")).toBeInTheDocument();
        expect(screen.queryByTestId("react-flow")).not.toBeInTheDocument();
    });

    it("shows the no-data state when the response contains no nodes", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({
                data: { nodes: [], edges: [] } as unknown as LineageGraphResponse,
            }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);
        expect(screen.getByText("No lineage data available")).toBeInTheDocument();
        expect(screen.queryByTestId("react-flow")).not.toBeInTheDocument();
    });

    it("renders every lineage node through its type-specific component", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({ data: lineageResponse }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);

        const flow = screen.getByTestId("react-flow");
        expect(within(flow).getByText("Vessel Tracks")).toBeInTheDocument();
        expect(within(flow).getByText("Joined Output")).toBeInTheDocument();
        expect(within(flow).getByText("Spatial Join")).toBeInTheDocument();
        expect(within(flow).getByText("roots-geospatial-geoprocessing")).toBeInTheDocument();

        // dataset nodes go through LineageDatasetNode, invocations through
        // LineageInvocationNode
        expect(screen.getAllByTestId("flow-node-dataset")).toHaveLength(2);
        expect(screen.getAllByTestId("flow-node-invocation")).toHaveLength(1);
        // spatial dataset icon rendered by the real dataset node component
        expect(within(flow).getByTestId("lucide-globe")).toBeInTheDocument();
    });

    it("maps response edges to graph edges between the same node ids", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({ data: lineageResponse }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);

        const props = xyflowMock.__captured.props as unknown as {
            nodes: {
                id: string;
                type: string;
                position: { x: number; y: number };
                sourcePosition: string;
                targetPosition: string;
            }[];
            edges: { source: string; target: string }[];
        };
        expect(props.edges.map((e) => [e.source, e.target])).toEqual([
            ["ds-root", "inv-1"],
            ["inv-1", "ds-out"],
        ]);
        expect(props.nodes.map((n) => n.id)).toEqual([
            "ds-root",
            "inv-1",
            "ds-out",
        ]);
    });

    it("lays the graph out top-to-bottom (root above descendants)", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({ data: lineageResponse }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);

        const props = xyflowMock.__captured.props as unknown as {
            nodes: {
                id: string;
                position: { x: number; y: number };
                sourcePosition: string;
                targetPosition: string;
            }[];
        };
        const byId = Object.fromEntries(props.nodes.map((n) => [n.id, n]));
        // TB rankdir: edges leave the bottom, enter the top, and ranks
        // increase downward
        expect(byId["ds-root"].sourcePosition).toBe("bottom");
        expect(byId["ds-root"].targetPosition).toBe("top");
        expect(byId["ds-root"].position.y).toBeLessThan(
            byId["inv-1"].position.y,
        );
        expect(byId["inv-1"].position.y).toBeLessThan(
            byId["ds-out"].position.y,
        );
    });

    it("highlights the root dataset as the one being viewed", () => {
        mockUseDatasetLineage.mockReturnValue(
            hookResult({ data: lineageResponse }),
        );
        render(<LineageViewport id="lv-1" state={{ datasetId: "ds-root" }} />);

        const [rootNode, otherNode] = screen.getAllByTestId("flow-node-dataset");
        expect(within(rootNode).getByText("● viewing")).toBeInTheDocument();
        expect(rootNode.firstElementChild).toHaveClass("border-accent");
        expect(within(otherNode).queryByText("● viewing")).not.toBeInTheDocument();
        expect(otherNode.firstElementChild).not.toHaveClass("border-accent");
    });
});

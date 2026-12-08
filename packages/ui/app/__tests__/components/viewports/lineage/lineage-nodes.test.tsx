/**
 * Contract under test: components/viewports/lineage/lineage-nodes.tsx
 *
 * LineageDatasetNode({ data }) renders a dataset card for a React Flow graph:
 *  - Always shows data.label.
 *  - Icon selection: spatial datasets show a Globe icon; non-spatial
 *    unstructured datasets show a FileText icon; everything else shows a
 *    Database icon (spatial wins over unstructured).
 *  - A status dot encodes data.status: complete→accent, pending→warning,
 *    failed→error, collecting→info, anything else (incl. missing)→tertiary.
 *  - data.source, when present, is rendered as secondary text; hidden otherwise.
 *  - When data._isRoot is true the card is highlighted (accent border) and a
 *    "● viewing" badge is rendered; otherwise neither appears.
 *  - Connection handles: a target Handle is rendered iff data._hasIncoming,
 *    a source Handle iff data._hasOutgoing. Handle positions come from the
 *    React Flow node (sourcePosition/targetPosition via useNodeId/getNode),
 *    defaulting to Bottom (source) / Top (target) when unavailable.
 *
 * LineageInvocationNode({ data }) renders a tool-call pill:
 *  - Title precedence: data.label, else the last dot-segment of
 *    data.tool_name, else the literal "Tool Call".
 *  - A status dot appears only for a non-complete status (failed calls are
 *    recorded now, and reach this graph whenever they read a dataset).
 *  - data.server_id, when present, is rendered under the title.
 *  - Same handle rules (incoming→target, outgoing→source) and position
 *    resolution as the dataset node.
 */
import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

// Boundary mock: @xyflow/react hooks/components only work inside a live
// ReactFlow canvas, which jsdom cannot host.
const mockGetNode = jest.fn();
let mockNodeId: string | null = null;
jest.mock("@xyflow/react", () => ({
    Position: { Top: "top", Bottom: "bottom", Left: "left", Right: "right" },
    Handle: ({ type, position }: { type: string; position: string }) => (
        <div data-testid={`handle-${type}`} data-position={position} />
    ),
    useNodeId: () => mockNodeId,
    useReactFlow: () => ({ getNode: mockGetNode }),
}));

import {
    LineageDatasetNode,
    LineageInvocationNode,
} from "@/components/viewports/lineage/lineage-nodes";

type DatasetData = React.ComponentProps<typeof LineageDatasetNode>["data"];
type InvocationData = React.ComponentProps<typeof LineageInvocationNode>["data"];

function datasetData(overrides: Partial<DatasetData> = {}): DatasetData {
    return {
        id: "ds-1",
        type: "dataset",
        label: "Vessel Tracks",
        _hasIncoming: false,
        _hasOutgoing: false,
        ...overrides,
    } as DatasetData;
}

function invocationData(
    overrides: Partial<InvocationData> = {},
): InvocationData {
    return {
        id: "inv-1",
        type: "invocation",
        label: "Buffer Features",
        _hasIncoming: false,
        _hasOutgoing: false,
        ...overrides,
    } as InvocationData;
}

function statusDot(container: HTMLElement): HTMLElement {
    const dot = container.querySelector("span.rounded-full");
    if (!dot) throw new Error("status dot not found");
    return dot as HTMLElement;
}

beforeEach(() => {
    jest.clearAllMocks();
    mockNodeId = null;
    mockGetNode.mockReturnValue(undefined);
});

describe("LineageDatasetNode", () => {
    it("renders the dataset label", () => {
        render(<LineageDatasetNode data={datasetData({ label: "AIS Feed" })} />);
        expect(screen.getByText("AIS Feed")).toBeInTheDocument();
    });

    describe("icon selection", () => {
        it("shows the globe icon for spatial datasets", () => {
            render(
                <LineageDatasetNode
                    data={datasetData({ is_spatial: true, structure: "unstructured" })}
                />,
            );
            expect(screen.getByTestId("lucide-globe")).toBeInTheDocument();
            expect(screen.queryByTestId("lucide-filetext")).not.toBeInTheDocument();
            expect(screen.queryByTestId("lucide-database")).not.toBeInTheDocument();
        });

        it("shows the file icon for non-spatial unstructured datasets", () => {
            render(
                <LineageDatasetNode
                    data={datasetData({ is_spatial: false, structure: "unstructured" })}
                />,
            );
            expect(screen.getByTestId("lucide-filetext")).toBeInTheDocument();
            expect(screen.queryByTestId("lucide-globe")).not.toBeInTheDocument();
        });

        it("shows the database icon for structured non-spatial datasets", () => {
            render(
                <LineageDatasetNode
                    data={datasetData({ is_spatial: false, structure: "tabular" })}
                />,
            );
            expect(screen.getByTestId("lucide-database")).toBeInTheDocument();
            expect(screen.queryByTestId("lucide-globe")).not.toBeInTheDocument();
            expect(screen.queryByTestId("lucide-filetext")).not.toBeInTheDocument();
        });
    });

    describe("status dot", () => {
        it.each([
            ["complete", "bg-accent"],
            ["pending", "bg-warning"],
            ["failed", "bg-error"],
            ["collecting", "bg-info"],
        ])("maps status %s to %s", (status, expectedClass) => {
            const { container } = render(
                <LineageDatasetNode data={datasetData({ status })} />,
            );
            expect(statusDot(container)).toHaveClass(expectedClass);
        });

        it("falls back to the tertiary color for unknown or missing status", () => {
            const { container: unknown } = render(
                <LineageDatasetNode data={datasetData({ status: "exploded" })} />,
            );
            expect(statusDot(unknown)).toHaveClass("bg-content-tertiary");

            const { container: missing } = render(
                <LineageDatasetNode data={datasetData({ status: null })} />,
            );
            expect(statusDot(missing)).toHaveClass("bg-content-tertiary");
        });
    });

    describe("source line", () => {
        it("renders the source when present", () => {
            render(
                <LineageDatasetNode data={datasetData({ source: "s3://bucket/x" })} />,
            );
            expect(screen.getByText("s3://bucket/x")).toBeInTheDocument();
        });

        it("omits the source line when absent", () => {
            const { container } = render(
                <LineageDatasetNode data={datasetData({ source: null })} />,
            );
            // only the label text node should exist besides icon/dot
            expect(container.textContent).toBe("Vessel Tracks");
        });
    });

    describe("root highlighting", () => {
        it("marks the root dataset with a viewing badge and accent border", () => {
            const { container } = render(
                <LineageDatasetNode
                    data={datasetData({ _isRoot: true } as Partial<DatasetData>)}
                />,
            );
            expect(screen.getByText("● viewing")).toBeInTheDocument();
            expect(container.firstChild).toHaveClass("border-accent");
        });

        it("does not mark non-root datasets", () => {
            const { container } = render(
                <LineageDatasetNode data={datasetData()} />,
            );
            expect(screen.queryByText("● viewing")).not.toBeInTheDocument();
            expect(container.firstChild).not.toHaveClass("border-accent");
        });
    });

    describe("handles", () => {
        it("renders no handles for an isolated node", () => {
            render(<LineageDatasetNode data={datasetData()} />);
            expect(screen.queryByTestId("handle-target")).not.toBeInTheDocument();
            expect(screen.queryByTestId("handle-source")).not.toBeInTheDocument();
        });

        it("renders a target handle only when the node has incoming edges", () => {
            render(
                <LineageDatasetNode data={datasetData({ _hasIncoming: true })} />,
            );
            expect(screen.getByTestId("handle-target")).toBeInTheDocument();
            expect(screen.queryByTestId("handle-source")).not.toBeInTheDocument();
        });

        it("renders a source handle only when the node has outgoing edges", () => {
            render(
                <LineageDatasetNode data={datasetData({ _hasOutgoing: true })} />,
            );
            expect(screen.getByTestId("handle-source")).toBeInTheDocument();
            expect(screen.queryByTestId("handle-target")).not.toBeInTheDocument();
        });

        it("defaults to top(target)/bottom(source) when the node is not registered", () => {
            render(
                <LineageDatasetNode
                    data={datasetData({ _hasIncoming: true, _hasOutgoing: true })}
                />,
            );
            expect(screen.getByTestId("handle-target")).toHaveAttribute(
                "data-position",
                "top",
            );
            expect(screen.getByTestId("handle-source")).toHaveAttribute(
                "data-position",
                "bottom",
            );
        });

        it("uses the React Flow node's declared handle positions when available", () => {
            mockNodeId = "ds-1";
            mockGetNode.mockReturnValue({
                sourcePosition: "right",
                targetPosition: "left",
            });
            render(
                <LineageDatasetNode
                    data={datasetData({ _hasIncoming: true, _hasOutgoing: true })}
                />,
            );
            expect(mockGetNode).toHaveBeenCalledWith("ds-1");
            expect(screen.getByTestId("handle-source")).toHaveAttribute(
                "data-position",
                "right",
            );
            expect(screen.getByTestId("handle-target")).toHaveAttribute(
                "data-position",
                "left",
            );
        });
    });
});

describe("LineageInvocationNode", () => {
    describe("status dot", () => {
        it("flags a failed call so it does not read as a success", () => {
            const { container } = render(
                <LineageInvocationNode
                    data={invocationData({ status: "failed" })}
                />,
            );
            expect(statusDot(container).className).toContain("bg-error");
        });

        it("omits the dot for a completed call", () => {
            const { container } = render(
                <LineageInvocationNode
                    data={invocationData({ status: "complete" })}
                />,
            );
            expect(container.querySelector("span.rounded-full")).toBeNull();
        });

        it("omits the dot when status is missing", () => {
            const { container } = render(
                <LineageInvocationNode data={invocationData()} />,
            );
            expect(container.querySelector("span.rounded-full")).toBeNull();
        });

        it("falls back to a neutral dot for an unmapped non-complete status", () => {
            const { container } = render(
                <LineageInvocationNode
                    data={invocationData({ status: "degraded" })}
                />,
            );
            expect(statusDot(container)).toHaveClass("bg-content-tertiary");
        });
    });

    it("renders the label when provided", () => {
        render(
            <LineageInvocationNode
                data={invocationData({
                    label: "Buffer Features",
                    tool_name: "roots.esri.buffer",
                })}
            />,
        );
        expect(screen.getByText("Buffer Features")).toBeInTheDocument();
        expect(screen.queryByText("buffer")).not.toBeInTheDocument();
    });

    it("falls back to the last segment of tool_name when label is missing", () => {
        render(
            <LineageInvocationNode
                data={invocationData({
                    label: undefined as unknown as string,
                    tool_name: "roots.esri.query_features",
                })}
            />,
        );
        expect(screen.getByText("query_features")).toBeInTheDocument();
    });

    it("uses the whole tool_name when it has no dots", () => {
        render(
            <LineageInvocationNode
                data={invocationData({
                    label: undefined as unknown as string,
                    tool_name: "buffer",
                })}
            />,
        );
        expect(screen.getByText("buffer")).toBeInTheDocument();
    });

    it('falls back to "Tool Call" when both label and tool_name are missing', () => {
        render(
            <LineageInvocationNode
                data={invocationData({
                    label: undefined as unknown as string,
                    tool_name: null,
                })}
            />,
        );
        expect(screen.getByText("Tool Call")).toBeInTheDocument();
    });

    it("renders the server id when present and hides it otherwise", () => {
        const { unmount } = render(
            <LineageInvocationNode
                data={invocationData({ server_id: "roots-geospatial-esri" })}
            />,
        );
        expect(screen.getByText("roots-geospatial-esri")).toBeInTheDocument();
        unmount();

        render(<LineageInvocationNode data={invocationData({ server_id: null })} />);
        expect(screen.queryByText("roots-geospatial-esri")).not.toBeInTheDocument();
    });

    it("renders handles according to edge direction flags", () => {
        render(
            <LineageInvocationNode
                data={invocationData({ _hasIncoming: true, _hasOutgoing: false })}
            />,
        );
        expect(screen.getByTestId("handle-target")).toBeInTheDocument();
        expect(screen.queryByTestId("handle-source")).not.toBeInTheDocument();
    });

    it("resolves handle positions from the registered React Flow node", () => {
        mockNodeId = "inv-1";
        mockGetNode.mockReturnValue({
            sourcePosition: "bottom",
            targetPosition: "top",
        });
        render(
            <LineageInvocationNode
                data={invocationData({ _hasIncoming: true, _hasOutgoing: true })}
            />,
        );
        expect(screen.getByTestId("handle-target")).toHaveAttribute(
            "data-position",
            "top",
        );
        expect(screen.getByTestId("handle-source")).toHaveAttribute(
            "data-position",
            "bottom",
        );
    });
});

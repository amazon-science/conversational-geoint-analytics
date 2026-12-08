"use client";

import { useMemo } from "react";
import { Loader2 } from "lucide-react";
import type { NodeTypes } from "@xyflow/react";
import type { LineageNode } from "@fangorn/core";

import { useDatasetLineage } from "@/hooks/use-dataset-lineage";
import { GraphContainer } from "../graph/graph-container";
import { layoutGraph } from "../graph/layout";
import type { GraphEdge, GraphNode } from "../graph/types";
import { LineageDatasetNode, LineageInvocationNode } from "./lineage-nodes";

const nodeTypes: NodeTypes = {
    dataset: LineageDatasetNode as any,
    invocation: LineageInvocationNode as any,
};

interface LineageViewportProps {
    id: string;
    state?: Record<string, unknown>;
}

export function LineageViewport({ state }: LineageViewportProps) {
    const datasetId = (state?.datasetId as string) ?? null;
    const { data, isLoading, error } = useDatasetLineage(datasetId);

    const layout = useMemo(() => {
        if (!data || data.nodes.length === 0) return null;

        const graphNodes: (GraphNode & LineageNode & { _isRoot?: boolean })[] =
            data.nodes.map((n) => ({
                ...n,
                id: n.id,
                _isRoot: n.id === data.root_id,
            }));

        const graphEdges: GraphEdge[] = data.edges.map((e) => ({
            from: e.source,
            to: e.target,
        }));

        return layoutGraph(graphNodes, graphEdges, {
            rankdir: "TB",
            ranksep: 100,
            nodesep: 40,
            nodeWidth: 200,
            nodeHeight: 60,
            nodeType: (node) => node.type,
        });
    }, [data]);

    if (!datasetId) {
        return (
            <div className="flex items-center justify-center h-full text-content-tertiary text-xs">
                No dataset selected
            </div>
        );
    }

    if (isLoading) {
        return (
            <div className="flex items-center justify-center h-full gap-2 text-content-tertiary text-xs">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Loading lineage...
            </div>
        );
    }

    if (error) {
        return (
            <div className="flex items-center justify-center h-full text-error-text text-xs">
                Failed to load lineage
            </div>
        );
    }

    if (!layout || layout.nodes.length === 0) {
        return (
            <div className="flex items-center justify-center h-full text-content-tertiary text-xs">
                No lineage data available
            </div>
        );
    }

    return (
        <GraphContainer
            nodes={layout.nodes}
            edges={layout.edges}
            nodeTypes={nodeTypes}
        />
    );
}

"use client";

import { useCallback } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  Controls,
  Background,
  BackgroundVariant,
  type NodeTypes,
  type EdgeTypes,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import type { PositionedEdge, PositionedNode } from "./types";
import { GraphEdge } from "./graph-edge";

interface GraphContainerProps<T = Record<string, unknown>> {
  nodes: PositionedNode<T>[];
  edges: PositionedEdge[];
  nodeTypes: NodeTypes;
  edgeTypes?: EdgeTypes;
  onNodeClick?: (nodeId: string, data: T) => void;
  className?: string;
}

const defaultEdgeTypes: EdgeTypes = { data: GraphEdge };

export function GraphContainer<T = Record<string, unknown>>({
  nodes,
  edges,
  nodeTypes,
  edgeTypes = defaultEdgeTypes,
  onNodeClick,
  className = "",
}: GraphContainerProps<T>) {
  const handleNodeClick = useCallback(
    (_event: React.MouseEvent, node: { id: string; data: unknown }) => {
      onNodeClick?.(node.id, node.data as T);
    },
    [onNodeClick],
  );

  return (
    <ReactFlowProvider>
      <div className={`w-full h-full ${className}`}>
        <ReactFlow
          nodes={nodes as any}
          edges={edges as any}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodeClick={handleNodeClick}
          fitView
          fitViewOptions={{ padding: 0.2 }}
          minZoom={0.3}
          maxZoom={2}
          proOptions={{ hideAttribution: true }}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={true}
        >
          <Background variant={BackgroundVariant.Dots} gap={16} size={0.5} />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
    </ReactFlowProvider>
  );
}

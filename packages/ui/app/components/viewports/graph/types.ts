/**
 * Shared types for DAG graph visualization.
 *
 * Used by both the execution-graph viewport (runtime DAG)
 * and the plan viewport (Aspen plan structure).
 */

export interface GraphNode {
  id: string;
}

export interface GraphEdge {
  from: string;
  to: string;
  label?: string;
}

export interface LayoutOptions {
  rankdir?: "LR" | "TB" | "RL" | "BT";
  nodesep?: number;
  ranksep?: number;
  marginx?: number;
  marginy?: number;
  nodeWidth?: number;
  nodeHeight?: number;
}

export interface PositionedNode<T = Record<string, unknown>> {
  id: string;
  type: string;
  position: { x: number; y: number };
  sourcePosition: "right" | "left" | "top" | "bottom";
  targetPosition: "right" | "left" | "top" | "bottom";
  data: T & { _hasIncoming: boolean; _hasOutgoing: boolean };
}

export interface PositionedEdge {
  id: string;
  source: string;
  target: string;
  type: string;
  data: { label?: string };
}

export interface LayoutResult<T = Record<string, unknown>> {
  nodes: PositionedNode<T>[];
  edges: PositionedEdge[];
}

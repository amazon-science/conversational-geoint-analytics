/**
 * Generic Dagre-based auto-layout for DAG visualization.
 *
 * Accepts any graph with {id} nodes and {from, to} edges,
 * returns positioned React Flow nodes and edges.
 */

import dagre from "@dagrejs/dagre";

import type {
  GraphEdge,
  GraphNode,
  LayoutOptions,
  LayoutResult,
  PositionedEdge,
  PositionedNode,
} from "./types";

const DEFAULTS: Required<LayoutOptions> = {
  rankdir: "LR",
  nodesep: 60,
  ranksep: 80,
  marginx: 40,
  marginy: 40,
  nodeWidth: 180,
  nodeHeight: 60,
};

export function layoutGraph<T extends GraphNode>(
  nodes: T[],
  edges: GraphEdge[],
  opts?: LayoutOptions & {
    nodeType?: (node: T) => string;
    edgeType?: string;
  },
): LayoutResult<T> {
  const config = { ...DEFAULTS, ...opts };
  const edgeType = opts?.edgeType ?? "data";
  const getNodeType = opts?.nodeType ?? (() => "default");

  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({
    rankdir: config.rankdir,
    nodesep: config.nodesep,
    ranksep: config.ranksep,
    marginx: config.marginx,
    marginy: config.marginy,
  });

  for (const node of nodes) {
    g.setNode(node.id, { width: config.nodeWidth, height: config.nodeHeight });
  }

  const hasIncoming = new Set<string>();
  const hasOutgoing = new Set<string>();
  for (const edge of edges) {
    hasIncoming.add(edge.to);
    hasOutgoing.add(edge.from);
    g.setEdge(edge.from, edge.to);
  }

  dagre.layout(g);

  const sourcePos =
    config.rankdir === "LR"
      ? "right"
      : config.rankdir === "RL"
        ? "left"
        : config.rankdir === "TB"
          ? "bottom"
          : "top";
  const targetPos =
    config.rankdir === "LR"
      ? "left"
      : config.rankdir === "RL"
        ? "right"
        : config.rankdir === "TB"
          ? "top"
          : "bottom";

  const positionedNodes: PositionedNode<T>[] = nodes.map((node) => {
    const pos = g.node(node.id);
    return {
      id: node.id,
      type: getNodeType(node),
      position: {
        x: pos.x - config.nodeWidth / 2,
        y: pos.y - config.nodeHeight / 2,
      },
      sourcePosition: sourcePos,
      targetPosition: targetPos,
      data: {
        ...node,
        _hasIncoming: hasIncoming.has(node.id),
        _hasOutgoing: hasOutgoing.has(node.id),
      },
    };
  });

  const positionedEdges: PositionedEdge[] = edges.map((edge, i) => ({
    id: `edge-${i}`,
    source: edge.from,
    target: edge.to,
    type: edgeType,
    data: { label: edge.label },
  }));

  return { nodes: positionedNodes, edges: positionedEdges };
}

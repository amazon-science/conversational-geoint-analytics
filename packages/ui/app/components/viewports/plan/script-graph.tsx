"use client";

import { useCallback, useMemo } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  BackgroundVariant,
  Handle,
  Position,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import dagre from "@dagrejs/dagre";
import "@xyflow/react/dist/style.css";
import type { ScriptGraph, ScriptGraphNode } from "@fangorn/core";

/**
 * Renders the script's dataflow diagram.
 *
 * The graph (nodes + edges) is computed SERVER-SIDE from the code's AST — this
 * component only lays it out and draws it. It derives no structure and parses no
 * Python; swapping the backend's extraction changes the picture with no UI edit.
 */

const NODE_WIDTH = 168;
const NODE_HEIGHT = 44;

/** Accent per step kind — the backend labels the kind, the UI just colors it. */
const KIND_STYLE: Record<string, { ring: string; dot: string; label: string }> = {
  source: {
    ring: "border-sky-500/40",
    dot: "bg-sky-500",
    label: "Source",
  },
  transform: {
    ring: "border-violet-500/40",
    dot: "bg-violet-500",
    label: "Transform",
  },
  model: {
    ring: "border-amber-500/40",
    dot: "bg-amber-500",
    label: "Model",
  },
  report: {
    ring: "border-emerald-500/40",
    dot: "bg-emerald-500",
    label: "Report",
  },
  persist: {
    ring: "border-teal-500/40",
    dot: "bg-teal-500",
    label: "Save",
  },
  script: {
    ring: "border-indigo-500/40",
    dot: "bg-indigo-500",
    label: "Script",
  },
  alert: {
    ring: "border-rose-500/40",
    dot: "bg-rose-500",
    label: "Alert",
  },
  other: {
    ring: "border-subtle",
    dot: "bg-content-tertiary",
    label: "Step",
  },
};

function kindStyle(kind: string) {
  return KIND_STYLE[kind] ?? KIND_STYLE.other;
}

type StepNodeData = { step: ScriptGraphNode };

/** One step box: kind dot, plain-English label, and the SDK call underneath. */
function StepNode({ data }: NodeProps) {
  const { step } = data as StepNodeData;
  const style = kindStyle(step.kind);
  return (
    <div
      className={`rounded border bg-surface px-2 py-1.5 ${style.ring}`}
      style={{ width: NODE_WIDTH }}
      title={`${style.label} — line ${step.line}`}
    >
      <Handle type="target" position={Position.Left} className="!bg-transparent !border-0" />
      <div className="flex items-center gap-1.5">
        <span className={`h-1.5 w-1.5 rounded-full flex-shrink-0 ${style.dot}`} />
        <span className="text-[10px] leading-tight text-content-primary line-clamp-2">
          {step.label}
        </span>
      </div>
      {step.call && (
        <p className="mt-0.5 pl-3 text-[9px] font-mono text-content-tertiary truncate">
          {step.call}
        </p>
      )}
      <Handle type="source" position={Position.Right} className="!bg-transparent !border-0" />
    </div>
  );
}

const NODE_TYPES = { step: StepNode };

/**
 * Position the server's graph left-to-right with dagre.
 *
 * Layout is the only thing computed here — it's presentation geometry, not
 * application logic (which steps exist and how they connect is the backend's).
 */
function layout(graph: ScriptGraph): { nodes: Node[]; edges: Edge[] } {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: "LR", nodesep: 18, ranksep: 44, marginx: 8, marginy: 8 });

  for (const n of graph.nodes) {
    g.setNode(n.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  }
  for (const e of graph.edges) {
    // Guard against an edge referencing a node the limit trimmed away.
    if (g.hasNode(e.source) && g.hasNode(e.target)) {
      g.setEdge(e.source, e.target);
    }
  }
  dagre.layout(g);

  const nodes: Node[] = graph.nodes.map((n) => {
    const pos = g.node(n.id);
    return {
      id: n.id,
      type: "step",
      // dagre centers nodes; react-flow positions from the top-left corner.
      position: {
        x: (pos?.x ?? 0) - NODE_WIDTH / 2,
        y: (pos?.y ?? 0) - NODE_HEIGHT / 2,
      },
      data: { step: n } satisfies StepNodeData,
      draggable: false,
      connectable: false,
    };
  });

  const edges: Edge[] = graph.edges.map((e) => ({
    id: `${e.source}->${e.target}`,
    source: e.source,
    target: e.target,
    animated: false,
    style: { strokeWidth: 1.25 },
  }));

  return { nodes, edges };
}

/**
 * Keeps the whole flow in frame when the container resizes.
 *
 * `fitView` only runs on mount, so SHRINKING the panel/window left the old
 * transform and pushed the graph out of view — and because zoom is disabled
 * (this is a diagram, not a canvas) the user had no way to zoom back out. Wired
 * as a REF CALLBACK (not an effect) so the observer attaches exactly when the
 * node does and detaches when React hands back null.
 */
function RefitOnResize() {
  const { fitView } = useReactFlow();

  const attach = useCallback(
    (el: HTMLDivElement | null) => {
      // Observe the flow container (this probe's parent). React 19 ref callbacks
      // may return a cleanup, so the observer is torn down on unmount without an
      // effect. ResizeObserver is guarded for non-DOM environments.
      const parent = el?.parentElement;
      if (!parent || typeof ResizeObserver === "undefined") return;
      const observer = new ResizeObserver(() => {
        // rAF so the fit measures the post-layout size, not the in-flight one.
        requestAnimationFrame(() => void fitView({ padding: 0.15 }));
      });
      observer.observe(parent);
      return () => observer.disconnect();
    },
    [fitView],
  );

  // Zero-size probe: it exists only to give the ref callback a mount point
  // inside the flow container.
  return <div ref={attach} className="hidden" data-testid="graph-refit" />;
}

export function ScriptGraphView({ graph }: { graph: ScriptGraph }) {
  const { nodes, edges } = useMemo(() => layout(graph), [graph]);

  if (nodes.length === 0) return null;

  // Height scales with the number of ranks so a long pipeline isn't squeezed
  // into a sliver, but stays bounded so the diagram never eats the viewport.
  const height = Math.min(360, Math.max(140, 90 + nodes.length * 22));

  return (
    <div
      className="border border-subtle rounded overflow-hidden bg-surface-elevated"
      style={{ height }}
      data-testid="script-graph"
    >
      <ReactFlowProvider>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          fitView
          fitViewOptions={{ padding: 0.15 }}
          proOptions={{ hideAttribution: true }}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
          panOnScroll={false}
          zoomOnScroll={false}
          zoomOnDoubleClick={false}
          preventScrolling={false}
        >
          <Background variant={BackgroundVariant.Dots} gap={14} size={1} />
          <RefitOnResize />
        </ReactFlow>
      </ReactFlowProvider>
    </div>
  );
}

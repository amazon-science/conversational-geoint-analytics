/**
 * Tests for components/viewports/graph/graph-edge.tsx
 *
 * CONTRACT (derived from exports, EdgeProps type, and the call site in
 * graph-container.tsx, where GraphEdge is registered as the "data" edge
 * type of a ReactFlow instance):
 *
 * GraphEdge is a react-flow custom edge renderer. Given the edge geometry
 * (sourceX/Y, targetX/Y, source/targetPosition) react-flow supplies:
 *
 * 1. It renders a smooth-step BaseEdge path connecting source to target.
 *    The path defaults to stroke "hsl(var(--border-medium))" with
 *    strokeWidth 1.5.
 * 2. The edge's `style` prop overrides those defaults (spread last), so an
 *    edge declared with e.g. style={{ stroke: "red" }} draws red but keeps
 *    the default strokeWidth.
 * 3. When `data.label` is a non-empty string, the label text is rendered in
 *    an EdgeLabelRenderer overlay, centered on the path midpoint via
 *    transform "translate(-50%, -50%) translate(<labelX>px,<labelY>px)"
 *    (labelX/labelY come from getSmoothStepPath, i.e. between the two
 *    endpoints), and is non-interactive (pointer-events: none).
 * 4. When `data` is absent, or data.label is absent/empty, no label element
 *    is rendered at all.
 */

import React from "react";
import { render } from "@testing-library/react";
import "@testing-library/jest-dom";
import "../../../helpers/react-flow-test-setup";
import {
  ReactFlow,
  ReactFlowProvider,
  Position,
  type Node,
  type Edge,
} from "@xyflow/react";
import { GraphEdge } from "@/components/viewports/graph/graph-edge";

// Two nodes laid out asymmetrically (x-midpoint and y-midpoint of the edge
// clearly different) so a swapped labelX/labelY would be detectable.
const nodes: Node[] = [
  {
    id: "a",
    position: { x: 0, y: 0 },
    data: { label: "A" },
    sourcePosition: Position.Right,
    targetPosition: Position.Left,
  },
  {
    id: "b",
    position: { x: 500, y: 40 },
    data: { label: "B" },
    sourcePosition: Position.Right,
    targetPosition: Position.Left,
  },
];

function renderFlow(edge: Partial<Edge>) {
  const edges: Edge[] = [
    { id: "e1", source: "a", target: "b", type: "data", ...edge },
  ];
  return render(
    <ReactFlowProvider>
      <div style={{ width: 800, height: 600 }}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          edgeTypes={{ data: GraphEdge }}
          fitView={false}
        />
      </div>
    </ReactFlowProvider>,
  );
}

function getEdgePath(container: HTMLElement): SVGPathElement {
  const path = container.querySelector<SVGPathElement>(
    ".react-flow__edge-path",
  );
  if (!path) throw new Error("edge path not rendered");
  return path;
}

describe("GraphEdge", () => {
  it("renders a connecting path with the default stroke styling", () => {
    const { container } = renderFlow({});
    const path = getEdgePath(container);

    // A real path between the two nodes, not an empty stub.
    expect(path.getAttribute("d")).toMatch(/^M/);
    expect(path.style.stroke).toBe("hsl(var(--border-medium))");
    expect(path.style.strokeWidth).toBe("1.5");
  });

  it("lets the edge's style prop override defaults while keeping the rest", () => {
    const { container } = renderFlow({ style: { stroke: "red" } });
    const path = getEdgePath(container);

    expect(path.style.stroke).toBe("red");
    // Un-overridden default survives the merge.
    expect(path.style.strokeWidth).toBe("1.5");
  });

  it("renders data.label centered on the path midpoint, non-interactive", () => {
    const { container, getByText } = renderFlow({
      data: { label: "42 rows" },
    });

    const label = getByText("42 rows");
    expect(label).toBeInTheDocument();
    // Rendered through EdgeLabelRenderer's overlay, not inside the SVG.
    expect(
      container.querySelector(".react-flow__edgelabel-renderer"),
    ).toContainElement(label);
    expect(label.style.pointerEvents).toBe("none");

    const m = label.style.transform.match(
      /^translate\(-50%, -50%\) translate\((-?[\d.]+)px,(-?[\d.]+)px\)$/,
    );
    expect(m).not.toBeNull();
    const labelX = parseFloat(m![1]);
    const labelY = parseFloat(m![2]);

    // Node A occupies x:[0,180] y:[0,60]; node B x:[500,680] y:[40,100]
    // (helper gives nodes 180x60). The smooth-step midpoint must sit in the
    // horizontal gap between the nodes and within the edge's vertical span.
    expect(labelX).toBeGreaterThan(180);
    expect(labelX).toBeLessThan(500);
    expect(labelY).toBeGreaterThanOrEqual(0);
    expect(labelY).toBeLessThanOrEqual(100);
  });

  it("renders no label element when data has no label", () => {
    const { container } = renderFlow({ data: {} });
    expect(
      container.querySelector(".react-flow__edgelabel-renderer")?.textContent,
    ).toBeFalsy();
  });

  it("renders no label element when data is absent entirely", () => {
    const { container } = renderFlow({});
    expect(
      container.querySelector(".react-flow__edgelabel-renderer")?.textContent,
    ).toBeFalsy();
  });
});

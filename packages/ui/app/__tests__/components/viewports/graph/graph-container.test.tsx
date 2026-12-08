/**
 * Contract of GraphContainer (components/viewports/graph/graph-container.tsx):
 *
 * A generic React Flow canvas for pre-positioned DAGs.
 * - Renders every provided node using the component registered for its
 *   `type` in the `nodeTypes` map, passing the node's `data` through.
 * - Renders every provided edge; when no `edgeTypes` prop is given, edges
 *   of type "data" render with the shared GraphEdge component (which shows
 *   `data.label` on the canvas).
 * - A custom `edgeTypes` map overrides the default edge renderer.
 * - Clicking a node invokes `onNodeClick(nodeId, data)` with that node's id
 *   and data payload; omitting the callback must not throw on click.
 * - The `className` prop is appended to the full-size wrapper element.
 * - The canvas is view-only: shows background + zoom controls without the
 *   interactivity toggle.
 */

import "../../../helpers/react-flow-test-setup";

import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { Handle, Position } from "@xyflow/react";

import { GraphContainer } from "@/components/viewports/graph/graph-container";
import { layoutGraph } from "@/components/viewports/graph/layout";

interface StepData {
  id: string;
  name: string;
}

// Minimal custom node with connection handles so edges can anchor.
function StepNode({ data }: { data: StepData }) {
  return (
    <div>
      step:{data.name}
      <Handle type="target" position={Position.Left} />
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

function buildGraph() {
  return layoutGraph<StepData>(
    [
      { id: "n1", name: "extract" },
      { id: "n2", name: "transform" },
    ],
    [{ from: "n1", to: "n2", label: "rows" }],
  );
}

describe("GraphContainer", () => {
  it("renders each node through the nodeTypes component with its data", () => {
    const { nodes, edges } = buildGraph();
    render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
      />,
    );
    expect(screen.getByText("step:extract")).toBeInTheDocument();
    expect(screen.getByText("step:transform")).toBeInTheDocument();
  });

  it("renders edges with the default GraphEdge renderer, showing edge labels", () => {
    const { nodes, edges } = buildGraph();
    render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
      />,
    );
    expect(screen.getByText("rows")).toBeInTheDocument();
  });

  it("uses a custom edgeTypes map when provided instead of the default", () => {
    const { nodes, edges } = buildGraph();
    const CustomEdge = () => <text>custom-edge</text>;
    render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
        edgeTypes={{ data: CustomEdge }}
      />,
    );
    expect(screen.getByText("custom-edge")).toBeInTheDocument();
    expect(screen.queryByText("rows")).not.toBeInTheDocument();
  });

  it("invokes onNodeClick with the clicked node's id and data", () => {
    const { nodes, edges } = buildGraph();
    const onNodeClick = jest.fn();
    render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
        onNodeClick={onNodeClick}
      />,
    );
    fireEvent.click(screen.getByText("step:transform"));
    expect(onNodeClick).toHaveBeenCalledTimes(1);
    const [id, data] = onNodeClick.mock.calls[0];
    expect(id).toBe("n2");
    expect(data).toMatchObject({ id: "n2", name: "transform" });
  });

  it("does not throw when a node is clicked and no onNodeClick is provided", () => {
    const { nodes, edges } = buildGraph();
    render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
      />,
    );
    expect(() =>
      fireEvent.click(screen.getByText("step:extract")),
    ).not.toThrow();
    expect(screen.getByText("step:extract")).toBeInTheDocument();
  });

  it("appends the className prop to the full-size wrapper", () => {
    const { nodes, edges } = buildGraph();
    const { container } = render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
        className="my-graph"
      />,
    );
    const wrapper = container.querySelector(".my-graph");
    expect(wrapper).not.toBeNull();
    expect(wrapper).toHaveClass("w-full", "h-full");
  });

  it("shows zoom controls without the interactivity toggle", () => {
    const { nodes, edges } = buildGraph();
    render(
      <GraphContainer
        nodes={nodes}
        edges={edges}
        nodeTypes={{ default: StepNode }}
      />,
    );
    expect(screen.getByRole("button", { name: /zoom in/i })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /zoom out/i }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /toggle interactivity/i }),
    ).not.toBeInTheDocument();
  });
});

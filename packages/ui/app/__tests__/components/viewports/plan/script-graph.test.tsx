/**
 * Tests for components/viewports/plan/script-graph.tsx
 *
 * ScriptGraphView renders the server-computed dataflow graph. The backend owns
 * WHICH steps exist and how they connect (AST-derived); this component only lays
 * them out (dagre) and draws them (react-flow). These tests pin that contract:
 * every backend node becomes a rendered step, an unknown `kind` still renders,
 * and an empty graph renders nothing at all.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { ScriptGraphView } from "@/components/viewports/plan/script-graph";
import type { ScriptGraph } from "@fangorn/core";

function node(over: Partial<ScriptGraph["nodes"][0]> = {}) {
  return {
    id: "n1",
    label: "Fetch data from usa_wildfires",
    kind: "source",
    call: "data.sources",
    line: 1,
    ...over,
  };
}

describe("ScriptGraphView", () => {
  it("renders nothing when the graph has no nodes", () => {
    const { container } = render(
      <ScriptGraphView graph={{ nodes: [], edges: [] }} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders a step box per backend node, with its label and call", () => {
    render(
      <ScriptGraphView
        graph={{
          nodes: [
            node(),
            node({
              id: "n2",
              label: "Run a SQL query",
              kind: "transform",
              call: "analytics.sql",
              line: 2,
            }),
          ],
          edges: [{ source: "n1", target: "n2" }],
        }}
      />,
    );
    expect(screen.getByTestId("script-graph")).toBeInTheDocument();
    expect(screen.getByText("Fetch data from usa_wildfires")).toBeInTheDocument();
    expect(screen.getByText("Run a SQL query")).toBeInTheDocument();
    // The dotted SDK call is shown under the label.
    expect(screen.getByText("data.sources")).toBeInTheDocument();
    expect(screen.getByText("analytics.sql")).toBeInTheDocument();
  });

  it("renders a node whose kind is unknown (styling falls back, never crashes)", () => {
    // A new backend kind must not break the diagram — it degrades to the
    // neutral style rather than throwing or dropping the step.
    render(
      <ScriptGraphView
        graph={{
          nodes: [node({ kind: "some-future-kind", label: "Do a new thing" })],
          edges: [],
        }}
      />,
    );
    expect(screen.getByText("Do a new thing")).toBeInTheDocument();
  });

  it("renders a node with no call text", () => {
    render(
      <ScriptGraphView
        graph={{ nodes: [node({ call: "", label: "Bare step" })], edges: [] }}
      />,
    );
    expect(screen.getByText("Bare step")).toBeInTheDocument();
  });

  it("ignores an edge that references a missing node", () => {
    // Defensive: the backend caps the step list, so an edge could out-live the
    // node it points at. That must not throw during layout.
    render(
      <ScriptGraphView
        graph={{
          nodes: [node()],
          edges: [{ source: "n1", target: "n-gone" }],
        }}
      />,
    );
    expect(screen.getByText("Fetch data from usa_wildfires")).toBeInTheDocument();
  });

  it("observes its container so the view re-fits when the panel resizes", () => {
    // fitView only runs on mount, so shrinking the panel used to push the graph
    // out of frame with no way back (zoom is intentionally disabled). The
    // component must watch the container and re-fit, then clean the observer up.
    const observe = jest.fn();
    const disconnect = jest.fn();
    const original = global.ResizeObserver;
    global.ResizeObserver = class {
      constructor(_cb: ResizeObserverCallback) {}
      observe = observe;
      unobserve = jest.fn();
      disconnect = disconnect;
    } as unknown as typeof ResizeObserver;

    try {
      const { unmount } = render(
        <ScriptGraphView graph={{ nodes: [node()], edges: [] }} />,
      );
      // react-flow constructs its own observers too; ours must be among them.
      expect(observe).toHaveBeenCalled();
      unmount();
      expect(disconnect).toHaveBeenCalled();
    } finally {
      global.ResizeObserver = original;
    }
  });

  it("renders a long pipeline (height clamps, all steps still present)", () => {
    const nodes = Array.from({ length: 14 }, (_, i) =>
      node({ id: `n${i + 1}`, label: `Step ${i + 1}`, line: i + 1 }),
    );
    const edges = nodes.slice(1).map((n, i) => ({
      source: nodes[i].id,
      target: n.id,
    }));
    render(<ScriptGraphView graph={{ nodes, edges }} />);
    expect(screen.getByText("Step 1")).toBeInTheDocument();
    expect(screen.getByText("Step 14")).toBeInTheDocument();
  });
});

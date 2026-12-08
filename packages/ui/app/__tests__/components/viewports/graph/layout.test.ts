/**
 * Contract of layoutGraph (components/viewports/graph/layout.ts):
 *
 * Given nodes [{id, ...extra}] and edges [{from, to, label?}], returns
 * { nodes: PositionedNode[], edges: PositionedEdge[] } where:
 *
 * - Every input node appears exactly once (same order), with:
 *   - `id` preserved
 *   - `type` from opts.nodeType(node), defaulting to "default"
 *   - `position` = dagre center minus half of nodeWidth/nodeHeight
 *     (top-left corner), non-negative given default margins
 *   - `sourcePosition`/`targetPosition` derived from rankdir:
 *     LR -> right/left, RL -> left/right, TB -> bottom/top, BT -> top/bottom
 *   - `data` spreads the original node plus `_hasIncoming`/`_hasOutgoing`
 *     flags computed from edge membership
 * - Every input edge appears in order, with id `edge-<index>`,
 *   source=from, target=to, type from opts.edgeType (default "data"),
 *   and data.label passthrough (undefined when absent)
 * - Layout is directional: for rankdir LR, a downstream node is strictly
 *   to the right of its upstream node; for TB, strictly below.
 * - Layout options (nodesep/ranksep/margins/node size) affect positions.
 */

// dagre uses structuredClone, not available in this jsdom environment
if (typeof globalThis.structuredClone !== "function") {
  globalThis.structuredClone = (v: unknown) => JSON.parse(JSON.stringify(v));
}

import { layoutGraph } from "@/components/viewports/graph/layout";
import type { GraphEdge } from "@/components/viewports/graph/types";

interface NamedNode {
  id: string;
  name?: string;
}

const chainNodes: NamedNode[] = [{ id: "a" }, { id: "b" }, { id: "c" }];
const chainEdges: GraphEdge[] = [
  { from: "a", to: "b", label: "ab" },
  { from: "b", to: "c" },
];

describe("layoutGraph", () => {
  describe("node output", () => {
    it("returns one positioned node per input node, preserving id and order", () => {
      const { nodes } = layoutGraph(chainNodes, chainEdges);
      expect(nodes.map((n) => n.id)).toEqual(["a", "b", "c"]);
    });

    it("defaults node type to 'default' and applies nodeType callback when given", () => {
      const plain = layoutGraph(chainNodes, chainEdges);
      expect(plain.nodes.map((n) => n.type)).toEqual([
        "default",
        "default",
        "default",
      ]);

      const typed = layoutGraph(chainNodes, chainEdges, {
        nodeType: (n) => (n.id === "b" ? "special" : "plain"),
      });
      expect(typed.nodes.map((n) => n.type)).toEqual([
        "plain",
        "special",
        "plain",
      ]);
    });

    it("spreads the original node fields into data", () => {
      const { nodes } = layoutGraph(
        [{ id: "x", name: "Extract" }] as NamedNode[],
        [],
      );
      expect(nodes[0].data.name).toBe("Extract");
      expect(nodes[0].data.id).toBe("x");
    });

    it("computes _hasIncoming/_hasOutgoing from edge membership", () => {
      const { nodes } = layoutGraph(chainNodes, chainEdges);
      const byId = Object.fromEntries(nodes.map((n) => [n.id, n.data]));
      // a: source only
      expect(byId.a._hasIncoming).toBe(false);
      expect(byId.a._hasOutgoing).toBe(true);
      // b: middle
      expect(byId.b._hasIncoming).toBe(true);
      expect(byId.b._hasOutgoing).toBe(true);
      // c: sink only
      expect(byId.c._hasIncoming).toBe(true);
      expect(byId.c._hasOutgoing).toBe(false);
    });

    it("marks isolated nodes as having neither incoming nor outgoing edges", () => {
      const { nodes } = layoutGraph(
        [{ id: "lonely" }, ...chainNodes],
        chainEdges,
      );
      const lonely = nodes.find((n) => n.id === "lonely")!;
      expect(lonely.data._hasIncoming).toBe(false);
      expect(lonely.data._hasOutgoing).toBe(false);
    });
  });

  describe("edge output", () => {
    it("maps each edge in order with indexed ids, source/target, and label passthrough", () => {
      const { edges } = layoutGraph(chainNodes, chainEdges);
      expect(edges).toEqual([
        {
          id: "edge-0",
          source: "a",
          target: "b",
          type: "data",
          data: { label: "ab" },
        },
        {
          id: "edge-1",
          source: "b",
          target: "c",
          type: "data",
          data: { label: undefined },
        },
      ]);
    });

    it("uses the provided edgeType for all edges", () => {
      const { edges } = layoutGraph(chainNodes, chainEdges, {
        edgeType: "control",
      });
      expect(edges.map((e) => e.type)).toEqual(["control", "control"]);
    });
  });

  describe("positioning", () => {
    it("places downstream nodes strictly to the right for default LR layout", () => {
      const { nodes } = layoutGraph(chainNodes, chainEdges);
      const [a, b, c] = nodes;
      expect(b.position.x).toBeGreaterThan(a.position.x);
      expect(c.position.x).toBeGreaterThan(b.position.x);
      // Chain has one rank per node, so vertical centers align
      expect(a.position.y).toBe(b.position.y);
    });

    it("places downstream nodes strictly below for TB layout", () => {
      const { nodes } = layoutGraph(chainNodes, chainEdges, { rankdir: "TB" });
      const [a, b, c] = nodes;
      expect(b.position.y).toBeGreaterThan(a.position.y);
      expect(c.position.y).toBeGreaterThan(b.position.y);
      expect(a.position.x).toBe(b.position.x);
    });

    it("offsets position by half the node size so position is the top-left corner", () => {
      // A single node lands at the margin center: (marginx + w/2, marginy + h/2).
      // Subtracting half the node size yields exactly the margins.
      const { nodes } = layoutGraph([{ id: "solo" }], [], {
        marginx: 40,
        marginy: 40,
        nodeWidth: 200,
        nodeHeight: 100,
      });
      expect(nodes[0].position).toEqual({ x: 40, y: 40 });
    });

    it("spaces ranks further apart when ranksep grows", () => {
      const near = layoutGraph(chainNodes, chainEdges, { ranksep: 50 });
      const far = layoutGraph(chainNodes, chainEdges, { ranksep: 300 });
      const gap = (r: typeof near) =>
        r.nodes[1].position.x - r.nodes[0].position.x;
      expect(gap(far)).toBeGreaterThan(gap(near));
    });
  });

  describe("handle orientation per rankdir", () => {
    it.each([
      ["LR", "right", "left"],
      ["RL", "left", "right"],
      ["TB", "bottom", "top"],
      ["BT", "top", "bottom"],
    ] as const)(
      "rankdir %s -> source %s / target %s",
      (rankdir, source, target) => {
        const { nodes } = layoutGraph(chainNodes, chainEdges, { rankdir });
        for (const node of nodes) {
          expect(node.sourcePosition).toBe(source);
          expect(node.targetPosition).toBe(target);
        }
      },
    );

    it("defaults to LR orientation when no rankdir given", () => {
      const { nodes } = layoutGraph(chainNodes, chainEdges);
      expect(nodes[0].sourcePosition).toBe("right");
      expect(nodes[0].targetPosition).toBe("left");
    });
  });

  describe("empty input", () => {
    it("returns empty nodes and edges for an empty graph", () => {
      const result = layoutGraph([], []);
      expect(result).toEqual({ nodes: [], edges: [] });
    });
  });
});

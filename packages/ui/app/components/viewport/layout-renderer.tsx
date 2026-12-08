"use client";

import type { LayoutNode } from "@/lib/types/viewport-types";
import { useViewportStore } from "@/lib/store";
import { ViewportShell } from "@/components/viewport/viewport-shell";
import { SplitHandle } from "@/components/viewport/split-handle";
import { useMediaQuery } from "@/hooks/use-media-query";

interface LayoutRendererProps {
  node: LayoutNode;
}

/**
 * Below this width the tiled layout stops fitting. 480 CSS px is a phone, or a
 * 1280px desktop window at 267% browser zoom, so WCAG 1.4.10 Reflow (400% zoom
 * = 320px) lands here while 200% zoom (640px) still gets the split layout.
 */
export const STACKED_LAYOUT_QUERY = "(max-width: 480px)";

/** Leaf viewports in reading order (first child before second, depth-first). */
function leafViewports(node: LayoutNode): Extract<LayoutNode, { type: "viewport" }>[] {
  if (node.type === "viewport") return [node];
  return node.children.flatMap(leafViewports);
}

/**
 * Renders the workspace layout. On narrow screens the split tree is flattened
 * into a single vertically scrolling column, so every pane keeps a usable width
 * and nothing is pushed off-screen (vertical scrolling is allowed by 1.4.10).
 */
export function LayoutRenderer({ node }: LayoutRendererProps) {
  const stacked = useMediaQuery(STACKED_LAYOUT_QUERY);
  return stacked ? <StackedLayout node={node} /> : <SplitLayout node={node} />;
}

function StackedLayout({ node }: LayoutRendererProps) {
  return (
    <div
      data-testid="stacked-layout"
      className="flex h-full w-full flex-col gap-2 overflow-y-auto overflow-x-hidden p-2"
    >
      {leafViewports(node).map((leaf) => (
        <div key={leaf.id} className="flex h-[24rem] w-full shrink-0">
          <ViewportShell id={leaf.id} type={leaf.viewport} state={leaf.state} />
        </div>
      ))}
    </div>
  );
}

function SplitLayout({ node }: LayoutRendererProps) {
  const resizeSplit = useViewportStore((s) => s.resizeSplit);

  if (node.type === "viewport") {
    return (
      <ViewportShell
        id={node.id}
        type={node.viewport}
        state={node.state}
      />
    );
  }

  const isHorizontal = node.direction === "horizontal";
  const [first, second] = node.children;

  return (
    <div
      className={`flex h-full w-full overflow-hidden ${
        isHorizontal ? "flex-row" : "flex-col"
      }`}
    >
      <div
        style={{
          [isHorizontal ? "width" : "height"]: `${node.ratio * 100}%`,
          minWidth: 0,
          minHeight: 0,
        }}
        className="flex"
      >
        <SplitLayout node={first} />
      </div>
      <SplitHandle
        direction={node.direction}
        onResize={(ratio) => resizeSplit(node.id, ratio)}
      />
      <div
        style={{
          [isHorizontal ? "width" : "height"]: `${(1 - node.ratio) * 100}%`,
          minWidth: 0,
          minHeight: 0,
        }}
        className="flex"
      >
        <SplitLayout node={second} />
      </div>
    </div>
  );
}

/**
 * CONTRACT (object-link.tsx):
 *
 * ObjectLink({ id, label?, viewportType, viewportState }):
 *  - Renders a button whose accessible text is `label` when provided,
 *    otherwise the `id`.
 *  - Clicking the button applies `viewportState` to the first viewport of
 *    `viewportType` in the viewport store layout (via
 *    setViewportStateByType), merging into any existing viewport state.
 *  - The click does NOT propagate to ancestor click handlers
 *    (stopPropagation), so it can live inside clickable cards.
 *
 * PlanLink({ planId, label? }):
 *  - Button labelled `label` or "Open Script"; clicking sets the "plan"
 *    viewport state to { viewMode: "detail", planId }.
 *
 * AlertLink({ alertId, label? }):
 *  - Button labelled `label` or "Open Alert"; clicking sets the "alerts"
 *    viewport state to { viewMode: "detail", alertId }.
 *
 * DatasetLink({ datasetId, label? }):
 *  - Button labelled `label` or "Open Dataset"; clicking runs the
 *    `open_dataset` UI action: writes the dataset's detail into the Explorer's
 *    state (creating the Explorer when none is open) and focuses it.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

import {
  ObjectLink,
  PlanLink,
  AlertLink,
  DatasetLink,
} from "@/components/chat/event-renderers/tool-renderers/object-link";
import { findViewportByType, useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

function viewportNode(
  id: string,
  viewport: string,
  state: Record<string, unknown> = {},
): LayoutNode {
  return { type: "viewport", id, viewport, state } as LayoutNode;
}

function layoutWithAllViewports(): LayoutNode {
  return {
    type: "split",
    id: "root",
    direction: "horizontal",
    ratio: 0.5,
    children: [
      viewportNode("vp-plan", "plan", { existing: "keep-me" }),
      {
        type: "split",
        id: "inner",
        direction: "vertical",
        ratio: 0.5,
        children: [
          viewportNode("vp-alerts", "alerts"),
          viewportNode("vp-explorer", "explorer"),
        ],
      },
    ],
  } as LayoutNode;
}

function getViewportState(id: string): Record<string, unknown> | undefined {
  const walk = (node: LayoutNode): LayoutNode | null => {
    if (node.id === id) return node;
    if (node.type === "split") {
      return walk(node.children[0]) || walk(node.children[1]);
    }
    return null;
  };
  const node = walk(useViewportStore.getState().layout);
  return node && node.type === "viewport"
    ? (node.state as Record<string, unknown> | undefined)
    : undefined;
}

beforeEach(() => {
  useViewportStore.setState({ layout: layoutWithAllViewports() });
  useSelectionStore.getState().reset();
});

describe("ObjectLink", () => {
  it("renders the label when provided", () => {
    render(
      <ObjectLink
        id="obj-1"
        label="My Label"
        viewportType="plan"
        viewportState={{}}
      />,
    );
    expect(screen.getByRole("button", { name: /My Label/ })).toBeInTheDocument();
    expect(screen.queryByText("obj-1")).not.toBeInTheDocument();
  });

  it("falls back to the id when no label is given", () => {
    render(<ObjectLink id="obj-42" viewportType="plan" viewportState={{}} />);
    expect(screen.getByRole("button", { name: /obj-42/ })).toBeInTheDocument();
  });

  it("applies viewportState to the matching viewport type on click, merging existing state", async () => {
    const user = userEvent.setup();
    render(
      <ObjectLink
        id="obj-1"
        label="Go"
        viewportType="plan"
        viewportState={{ viewMode: "detail", planId: "p-9" }}
      />,
    );

    await user.click(screen.getByRole("button", { name: /Go/ }));

    expect(getViewportState("vp-plan")).toEqual({
      existing: "keep-me",
      viewMode: "detail",
      planId: "p-9",
    });
    // Other viewports untouched
    expect(getViewportState("vp-alerts")).toEqual({});
  });

  it("stops click propagation to ancestors while still updating the store", async () => {
    const user = userEvent.setup();
    const parentClick = jest.fn();
    render(
      <div onClick={parentClick}>
        <ObjectLink
          id="obj-1"
          label="Inner"
          viewportType="alerts"
          viewportState={{ hit: true }}
        />
      </div>,
    );

    await user.click(screen.getByRole("button", { name: /Inner/ }));

    expect(getViewportState("vp-alerts")).toEqual({ hit: true });
    expect(parentClick).not.toHaveBeenCalled();
  });
});

describe("PlanLink", () => {
  it('defaults label to "Open Script" and targets the plan viewport', async () => {
    const user = userEvent.setup();
    render(<PlanLink planId="plan-123" />);

    const btn = screen.getByRole("button", { name: /Open Script/ });
    await user.click(btn);

    expect(getViewportState("vp-plan")).toMatchObject({
      viewMode: "detail",
      planId: "plan-123",
    });
  });

  it("uses a custom label when provided", () => {
    render(<PlanLink planId="plan-123" label="See the script" />);
    expect(
      screen.getByRole("button", { name: /See the script/ }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Open Script")).not.toBeInTheDocument();
  });
});

describe("AlertLink", () => {
  it('defaults label to "Open Alert" and targets the alerts viewport', async () => {
    const user = userEvent.setup();
    render(<AlertLink alertId="alert-7" />);

    await user.click(screen.getByRole("button", { name: /Open Alert/ }));

    expect(getViewportState("vp-alerts")).toEqual({
      viewMode: "detail",
      alertId: "alert-7",
    });
    // Plan viewport not touched by alert link
    expect(getViewportState("vp-plan")).toEqual({ existing: "keep-me" });
  });

  it("uses a custom label when provided", () => {
    render(<AlertLink alertId="alert-7" label="Alert details" />);
    expect(
      screen.getByRole("button", { name: /Alert details/ }),
    ).toBeInTheDocument();
  });
});

describe("DatasetLink", () => {
  it('defaults label to "Open Dataset" and targets the explorer viewport', async () => {
    const user = userEvent.setup();
    render(<DatasetLink datasetId="ds-55" />);

    await user.click(screen.getByRole("button", { name: /Open Dataset/ }));

    const selection = useSelectionStore.getState();
    expect(selection.focus).toEqual({ kind: "dataset", datasetId: "ds-55" });
    expect(getViewportState("vp-explorer")).toEqual({
      viewMode: "detail",
      objectId: "ds-55",
      tab: "rows",
    });
  });

  it("creates the Explorer when none is open", async () => {
    const user = userEvent.setup();
    useViewportStore.getState().setLayout(viewportNode("vp-chat", "chat"));
    render(<DatasetLink datasetId="ds-55" />);

    await user.click(screen.getByRole("button", { name: /Open Dataset/ }));

    const explorer = findViewportByType(useViewportStore.getState().layout, "explorer");
    expect(explorer?.type === "viewport" && explorer.state).toEqual({
      viewMode: "detail",
      objectId: "ds-55",
      tab: "rows",
    });
  });

  it("uses a custom label when provided", () => {
    render(<DatasetLink datasetId="ds-55" label="Browse data" />);
    expect(
      screen.getByRole("button", { name: /Browse data/ }),
    ).toBeInTheDocument();
  });
});

/**
 * CONTRACT (execution-card.tsx):
 *
 * executeScriptRenderer (ToolRenderer):
 *  - match(toolName): true iff toolName contains "ExecuteScript".
 *  - summary(_, result): accepts a JSON string or object. When result has
 *    execution_id, script_id and status === "submitted", returns
 *    `Execution submitted: <first 8 chars of execution_id>...`; otherwise
 *    returns the generic "Script execution submitted".
 *  - detail(_, result): null for unparseable/non-submitted results.
 *    Otherwise renders a card showing "Script Execution", the status badge
 *    text, the full execution id, and a PlanLink labelled "Open script" that
 *    opens the script viewport for script_id.
 *
 * executionStatusRenderer (ToolRenderer):
 *  - match(toolName): true iff toolName contains "GetExecutionStatus".
 *  - summary: for results whose status is any status Entmoot emits
 *    (the ExecutionStatus enum plus timed_out), returns "Status: <status>"
 *    plus optional " — NN%" (progress rounded from a 0..1 fraction) and
 *    " — <current_node>". Unrecognized
 *    results give "Execution status".
 *  - detail: null for unrecognized results. Otherwise renders
 *    "Execution Status", the status text, a progress bar sized to the
 *    rounded percentage when progress is present (including 0), the current
 *    node line when present, and the error text when present.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

import {
  executeScriptRenderer,
  executionStatusRenderer,
} from "@/components/chat/event-renderers/tool-renderers/execution-card";
import { useViewportStore } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

const submitted = {
  execution_id: "abcdef1234567890",
  script_id: "script-1",
  status: "submitted",
};

describe("executeScriptRenderer", () => {
  describe("match", () => {
    it("matches tool names containing ExecuteScript", () => {
      expect(executeScriptRenderer.match("XylemExecuteScript", null)).toBe(true);
      expect(executeScriptRenderer.match("ExecuteScriptTool", null)).toBe(true);
    });
    it("rejects other tool names", () => {
      expect(executeScriptRenderer.match("GetExecutionStatus", null)).toBe(false);
      expect(executeScriptRenderer.match("SaveScript", null)).toBe(false);
    });
  });

  describe("summary", () => {
    it("shows truncated execution id for a submitted result object", () => {
      expect(executeScriptRenderer.summary("t", submitted)).toBe(
        "Execution submitted: abcdef12...",
      );
    });

    it("parses JSON string results", () => {
      expect(executeScriptRenderer.summary("t", JSON.stringify(submitted))).toBe(
        "Execution submitted: abcdef12...",
      );
    });

    it("falls back to generic text for invalid JSON strings", () => {
      expect(executeScriptRenderer.summary("t", "not json {")).toBe(
        "Script execution submitted",
      );
    });

    it("falls back when status is not submitted", () => {
      expect(
        executeScriptRenderer.summary("t", { ...submitted, status: "running" }),
      ).toBe("Script execution submitted");
    });

    it("falls back when required fields are missing or result is not an object", () => {
      expect(
        executeScriptRenderer.summary("t", {
          execution_id: "x",
          status: "submitted",
        }),
      ).toBe("Script execution submitted");
      expect(executeScriptRenderer.summary("t", null)).toBe(
        "Script execution submitted",
      );
      expect(executeScriptRenderer.summary("t", 42)).toBe(
        "Script execution submitted",
      );
    });
  });

  describe("detail", () => {
    it("returns null when the result is not a submitted execution", () => {
      expect(executeScriptRenderer.detail("t", { status: "running" })).toBeNull();
      expect(executeScriptRenderer.detail("t", "garbage")).toBeNull();
    });

    it("renders the execution card with status, full id, and plan link", () => {
      render(<>{executeScriptRenderer.detail("t", submitted)}</>);

      expect(screen.getByText("Script Execution")).toBeInTheDocument();
      expect(screen.getByText("submitted")).toBeInTheDocument();
      expect(
        screen.getByText(/Execution: abcdef1234567890/),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: /Open script/ }),
      ).toBeInTheDocument();
    });

    it("links the script viewport to script_id, not execution_id", async () => {
      const user = userEvent.setup();
      useViewportStore.setState({
        layout: {
          type: "viewport",
          id: "vp-plan",
          viewport: "plan",
          state: {},
        } as LayoutNode,
      });

      render(<>{executeScriptRenderer.detail("t", submitted)}</>);
      await user.click(screen.getByRole("button", { name: /Open script/ }));

      const layout = useViewportStore.getState().layout as {
        type: string;
        state?: Record<string, unknown>;
      };
      expect(layout.state).toEqual({ viewMode: "detail", planId: "script-1" });
    });
  });
});

describe("executionStatusRenderer", () => {
  describe("match", () => {
    it("matches tool names containing GetExecutionStatus", () => {
      expect(
        executionStatusRenderer.match("EntmootGetExecutionStatus", null),
      ).toBe(true);
    });
    it("rejects other tool names", () => {
      expect(executionStatusRenderer.match("ExecuteScript", null)).toBe(false);
    });
  });

  describe("summary", () => {
    it("shows only the status when no progress or node", () => {
      expect(executionStatusRenderer.summary("t", { status: "queued" })).toBe(
        "Status: queued",
      );
    });

    it("includes rounded percentage and current node", () => {
      expect(
        executionStatusRenderer.summary("t", {
          status: "running",
          progress: 0.756,
          current_node: "join_step",
        }),
      ).toBe("Status: running — 76% — join_step");
    });

    it("includes 0% when progress is exactly zero", () => {
      expect(
        executionStatusRenderer.summary("t", { status: "running", progress: 0 }),
      ).toBe("Status: running — 0%");
    });

    it("accepts JSON string results", () => {
      expect(
        executionStatusRenderer.summary(
          "t",
          JSON.stringify({ status: "completed", progress: 1 }),
        ),
      ).toBe("Status: completed — 100%");
    });

    it.each([
      "queued",
      "running",
      "awaiting_training",
      "completed",
      "failed",
      "cancelling",
      "cancelled",
      "timed_out",
    ])("recognises the %s status Entmoot emits", (status) => {
      expect(executionStatusRenderer.summary("t", { status })).toBe(
        `Status: ${status}`,
      );
    });

    it("falls back for unknown statuses and unparseable results", () => {
      expect(
        executionStatusRenderer.summary("t", { status: "exploded" }),
      ).toBe("Execution status");
      expect(executionStatusRenderer.summary("t", { status: 5 })).toBe(
        "Execution status",
      );
      expect(executionStatusRenderer.summary("t", "{{bad")).toBe(
        "Execution status",
      );
      expect(executionStatusRenderer.summary("t", null)).toBe(
        "Execution status",
      );
    });
  });

  describe("detail", () => {
    it("returns null for unrecognized results", () => {
      expect(executionStatusRenderer.detail("t", { status: "nope" })).toBeNull();
      expect(executionStatusRenderer.detail("t", "bad json {")).toBeNull();
    });

    it("renders status text without progress bar, node, or error when absent", () => {
      const { container } = render(
        <>{executionStatusRenderer.detail("t", { status: "queued" })}</>,
      );

      expect(screen.getByText("Execution Status")).toBeInTheDocument();
      expect(screen.getByText("queued")).toBeInTheDocument();
      expect(screen.queryByText(/Current:/)).not.toBeInTheDocument();
      // No progress bar rendered
      expect(container.querySelector('[style*="width"]')).toBeNull();
    });

    it("renders a progress bar sized to the rounded percentage", () => {
      const { container } = render(
        <>
          {executionStatusRenderer.detail("t", {
            status: "running",
            progress: 0.42,
          })}
        </>,
      );

      const bar = container.querySelector('[style*="width"]') as HTMLElement;
      expect(bar).not.toBeNull();
      expect(bar.style.width).toBe("42%");
    });

    it("renders the progress bar even when progress is 0", () => {
      const { container } = render(
        <>
          {executionStatusRenderer.detail("t", {
            status: "running",
            progress: 0,
          })}
        </>,
      );
      const bar = container.querySelector('[style*="width"]') as HTMLElement;
      expect(bar).not.toBeNull();
      expect(bar.style.width).toBe("0%");
    });

    it.each(["cancelling", "cancelled", "awaiting_training", "timed_out"])(
      "renders the card with a coloured badge for %s",
      (status) => {
        render(<>{executionStatusRenderer.detail("t", { status })}</>);

        expect(screen.getByText("Execution Status")).toBeInTheDocument();
        const badge = screen.getByText(status);
        const queued = render(
          <>{executionStatusRenderer.detail("t", { status: "queued" })}</>,
        );
        const queuedBadge = queued.getByText("queued");
        expect(badge.className).not.toBe(queuedBadge.className);
      },
    );

    it("renders current node and error when present", () => {
      render(
        <>
          {executionStatusRenderer.detail("t", {
            status: "failed",
            current_node: "spatial_join",
            error: "DuckDB out of memory",
          })}
        </>,
      );

      expect(screen.getByText("failed")).toBeInTheDocument();
      expect(screen.getByText("Current: spatial_join")).toBeInTheDocument();
      expect(screen.getByText("DuckDB out of memory")).toBeInTheDocument();
    });
  });
});

/**
 * CONTRACT — scheduleScriptRenderer (ToolRenderer):
 *
 * match(toolName):
 *   - true whenever toolName contains "ScheduleScript" (result-agnostic).
 *
 * summary(toolName, result):
 *   - For a parseable schedule result (object or JSON string with
 *     `schedule` and `status === "scheduled"`):
 *     `Scheduled: <human cron> (<timezone>)` — cron humanized via cronstrue,
 *     falling back to the raw cron string when it cannot be parsed.
 *   - Otherwise the generic "Plan scheduled".
 *
 * detail(toolName, result):
 *   - null for unparseable results (including status !== "scheduled").
 *   - Otherwise a card with the humanized cron, the timezone, and an
 *     "Open Script" link that pushes { viewMode: "detail", planId: script_id }
 *     into the plan viewport state.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { scheduleScriptRenderer } from "@/components/chat/event-renderers/tool-renderers/schedule-card";
import { useViewportStore } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

const validResult = {
  script_id: "script-777",
  schedule: { cron: "0 9 * * 1", timezone: "UTC", enabled: true },
  status: "scheduled",
};

describe("scheduleScriptRenderer.match", () => {
  it("matches any ScheduleScript tool regardless of result", () => {
    expect(scheduleScriptRenderer.match("ScheduleScript", null)).toBe(true);
    expect(scheduleScriptRenderer.match("entmoot___ScheduleScriptTool", "junk")).toBe(true);
  });

  it("does not match unrelated tools", () => {
    expect(scheduleScriptRenderer.match("CreatePlan", validResult)).toBe(false);
    expect(scheduleScriptRenderer.match("DeleteScript", validResult)).toBe(false);
  });
});

describe("scheduleScriptRenderer.summary", () => {
  it("humanizes the cron and includes the timezone", () => {
    const s = scheduleScriptRenderer.summary("ScheduleScript", validResult);
    expect(s).toMatch(/^Scheduled: /);
    expect(s).toMatch(/monday/i);
    expect(s).toContain("(UTC)");
    expect(s).not.toContain("0 9 * * 1");
  });

  it("accepts a JSON string result", () => {
    const s = scheduleScriptRenderer.summary(
      "ScheduleScript",
      JSON.stringify(validResult),
    );
    expect(s).toMatch(/monday/i);
  });

  it("falls back to the raw cron when it cannot be humanized", () => {
    const result = {
      script_id: "script-p",
      schedule: { cron: "@bogus", timezone: "America/New_York", enabled: true },
      status: "scheduled",
    };
    expect(scheduleScriptRenderer.summary("ScheduleScript", result)).toBe(
      "Scheduled: @bogus (America/New_York)",
    );
  });

  it("falls back to 'Script scheduled' for unparseable results", () => {
    expect(scheduleScriptRenderer.summary("ScheduleScript", "not json")).toBe(
      "Script scheduled",
    );
    expect(scheduleScriptRenderer.summary("ScheduleScript", null)).toBe(
      "Script scheduled",
    );
    // status must be exactly "scheduled"
    expect(
      scheduleScriptRenderer.summary("ScheduleScript", {
        ...validResult,
        status: "pending",
      }),
    ).toBe("Script scheduled");
    // schedule must be present
    expect(
      scheduleScriptRenderer.summary("ScheduleScript", { status: "scheduled" }),
    ).toBe("Script scheduled");
  });
});

describe("scheduleScriptRenderer.detail", () => {
  beforeEach(() => {
    const planViewport: LayoutNode = {
      type: "viewport",
      id: "vp-plan-test",
      viewport: "plan",
      state: {},
    } as LayoutNode;
    useViewportStore.setState({ layout: planViewport });
  });

  it("returns null for unparseable results", () => {
    expect(scheduleScriptRenderer.detail("ScheduleScript", "junk")).toBeNull();
    expect(
      scheduleScriptRenderer.detail("ScheduleScript", {
        ...validResult,
        status: "disabled",
      }),
    ).toBeNull();
  });

  it("renders the humanized cron and the timezone", () => {
    render(<>{scheduleScriptRenderer.detail("ScheduleScript", validResult)}</>);
    expect(screen.getByText(/monday/i)).toBeInTheDocument();
    expect(screen.getByText("UTC")).toBeInTheDocument();
  });

  it("renders the raw cron when it cannot be humanized", () => {
    const result = {
      script_id: "script-p",
      schedule: { cron: "@bogus", timezone: "UTC", enabled: true },
      status: "scheduled",
    };
    render(<>{scheduleScriptRenderer.detail("ScheduleScript", result)}</>);
    expect(screen.getByText("@bogus")).toBeInTheDocument();
  });

  it("Open Script link pushes detail state with script_id", async () => {
    const user = userEvent.setup();
    render(<>{scheduleScriptRenderer.detail("ScheduleScript", validResult)}</>);

    await user.click(screen.getByRole("button", { name: /open script/i }));

    const layout = useViewportStore.getState().layout as LayoutNode & {
      state?: Record<string, unknown>;
    };
    expect(layout.state).toMatchObject({
      viewMode: "detail",
      planId: "script-777",
    });
  });
});

/**
 * Tests for components/viewports/plan/plan-detail.tsx
 *
 * PlanDetail({ activePlanId, closePlan }) renders a single flat script
 * (plans-as-code) backed by usePlanDetail (client.xylem.getScript):
 *
 * 1. While the query is in flight it shows "Loading script...".
 * 2. If there is nothing to show (no script yet, no activePlanId, or a first
 *    fetch that failed) it shows "Failed to load script". A script already
 *    rendered SURVIVES a later transient failure, but a 404 is authoritative and
 *    replaces it with the not-found state. Both terminal states keep a back
 *    button.
 * 3. On success it renders a DetailHeader with the script name and a back
 *    button that calls closePlan. A "Scheduled" chip shows only when
 *    schedule_enabled.
 * 4. It renders the description, the schedule (human-readable cron + timezone
 *    + enabled/disabled), the sdk_scopes, the params table, and the code in a
 *    <pre> block. No react-flow graph, no node selection.
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PlanDetail } from "@/components/viewports/plan/plan-detail";

// The shared lucide-react mock is missing a few icons this component uses
// (ArrowLeft, Calendar, Clock, Code2). Extend it with a Proxy fallback.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const fallback = (name: string) => {
    const Icon = ReactLib.forwardRef((props: object, ref: unknown) =>
      ReactLib.createElement("svg", {
        ref,
        "data-testid": `lucide-${name.toLowerCase()}`,
        "aria-label": name,
        ...props,
      }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return new Proxy(actual, {
    get: (target, prop) =>
      prop in target ? target[prop as string] : fallback(String(prop)),
  });
});

// ---------------------------------------------------------------------------
// SDK client boundary mock (network)
// ---------------------------------------------------------------------------

const mockGetScript = jest.fn();
const mockListExecutions = jest.fn();
const mockExecuteScript = jest.fn();
const mockSaveScript = jest.fn();
const mockDeleteScript = jest.fn();
const mockSetScriptSchedule = jest.fn();
const mockGetExecutionStatus = jest.fn();
const mockGetExecution = jest.fn();
const mockGetDatasetData = jest.fn();

const mockClient = {
  workspace: "ws-1",
  xylem: {
    getDatasetData: (...args: unknown[]) => mockGetDatasetData(...args),
  },
  entmoot: {
    getScript: (...args: unknown[]) => mockGetScript(...args),
    listExecutions: (...args: unknown[]) => mockListExecutions(...args),
    getExecutionStatus: (...args: unknown[]) => mockGetExecutionStatus(...args),
    getExecution: (...args: unknown[]) => mockGetExecution(...args),
    executeScript: (...args: unknown[]) => mockExecuteScript(...args),
    saveScript: (...args: unknown[]) => mockSaveScript(...args),
    deleteScript: (...args: unknown[]) => mockDeleteScript(...args),
    setScriptSchedule: (...args: unknown[]) => mockSetScriptSchedule(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

function script(overrides: Record<string, unknown> = {}) {
  return {
    id: "script-1",
    workspace_id: "ws-1",
    name: "Vessel Plan",
    description: "Tracks dark vessels",
    code: 'fires = data.sources.usa_wildfires(where="1=1")\nfires',
    params: { region: "eu-west-1", limit: 100 },
    sdk_scopes: ["data", "catalog"],
    version: "0.2.0",
    cron_schedule: "0 12 * * *",
    schedule_timezone: "UTC",
    schedule_enabled: true,
    schedule_context: null,
    provenance: null,
    last_execution_id: null,
    last_run_at: null,
    next_run_at: null,
    steps: [],
    graph: { nodes: [], edges: [] },
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

const closePlanSpy = jest.fn();

function renderPlanDetail(activePlanId: string | null = "script-1") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <PlanDetail activePlanId={activePlanId} closePlan={closePlanSpy} />,
    {
      wrapper: ({ children }) => (
        <QueryClientProvider client={queryClient}>
          {children}
        </QueryClientProvider>
      ),
    },
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockGetScript.mockResolvedValue(script());
  mockListExecutions.mockResolvedValue({ items: [] });
  mockExecuteScript.mockResolvedValue({ execution_id: "exec-new" });
  mockSaveScript.mockResolvedValue(script());
  mockGetExecutionStatus.mockResolvedValue({
    execution_id: "exec-new",
    status: "completed",
    started_at: "2026-07-01T00:00:00Z",
    completed_at: "2026-07-01T00:00:07Z",
    duration_ms: 7200,
  });
  mockGetExecution.mockResolvedValue({
    id: "exec-new",
    status: "completed",
    started_at: "2026-07-01T00:00:00Z",
    completed_at: "2026-07-01T00:00:07Z",
    duration_ms: 7200,
    output_message: null,
    error: null,
  });
  mockGetDatasetData.mockResolvedValue({
    dataset_id: "ds-9",
    structure: "table",
    is_spatial: false,
    data: [],
    pagination: { limit: 100, offset: 0, count: 0, has_more: false },
  });
});

// ---------------------------------------------------------------------------
// Loading / error states
// ---------------------------------------------------------------------------

describe("PlanDetail loading and error states", () => {
  it("shows a loading indicator while the script is being fetched", async () => {
    let resolve!: (v: unknown) => void;
    mockGetScript.mockReturnValue(new Promise((r) => (resolve = r)));
    renderPlanDetail();
    expect(screen.getByText("Loading script...")).toBeInTheDocument();
    resolve(script());
    await screen.findByText("Vessel Plan");
  });

  it("shows an error message when the script fetch fails", async () => {
    mockGetScript.mockRejectedValue(new Error("nope"));
    renderPlanDetail();
    expect(
      await screen.findByText("Failed to load script"),
    ).toBeInTheDocument();
  });

  it("shows the error state when there is no active script", () => {
    renderPlanDetail(null);
    expect(screen.getByText("Failed to load script")).toBeInTheDocument();
    expect(mockGetScript).not.toHaveBeenCalled();
  });

  it("keeps the rendered script when a later poll fails transiently", async () => {
    // The pane polls every 15s. Blanking it on a failed refetch replaced a
    // perfectly good script with "Failed to load script" until a remount — one
    // 500 from a restarting service was enough, and the next poll repairs it.
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    mockGetScript.mockRejectedValue(
      Object.assign(new Error("upstream blew up"), { status: 500 }),
    );
    await act(async () => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });

    expect(screen.getByText("Vessel Plan")).toBeInTheDocument();
    expect(screen.queryByText("Failed to load script")).not.toBeInTheDocument();
  });

  it("drops the rendered script once it 404s, and still offers a way back", async () => {
    // A 404 IS authoritative. Preferring the cached copy kept offering Run now /
    // Set a schedule / Delete for a script that had been deleted underneath the
    // open pane, forever.
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    mockGetScript.mockRejectedValue(
      Object.assign(new Error("gone"), { status: 404 }),
    );
    await act(async () => {
      window.dispatchEvent(new Event("fangorn:refresh-datasets"));
    });

    expect(await screen.findByText(/no longer exists/i)).toBeInTheDocument();
    expect(screen.queryByText("Vessel Plan")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Run now/ }),
    ).not.toBeInTheDocument();
    // ...and it is not a "temporary problem — try again" dead end either.
    expect(screen.queryByText("Failed to load script")).not.toBeInTheDocument();

    // A stale planId in the layout tree must not strand the pane on this state.
    await userEvent.click(
      screen.getByLabelText("ArrowLeft").closest("button")!,
    );
    expect(closePlanSpy).toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Loaded script rendering
// ---------------------------------------------------------------------------

describe("PlanDetail loaded script", () => {
  it("renders the header with the script name and a Scheduled chip", async () => {
    renderPlanDetail();
    expect(await screen.findByText("Vessel Plan")).toBeInTheDocument();
    expect(screen.getByText("Scheduled")).toBeInTheDocument();
  });

  it("omits the Scheduled chip when scheduling is disabled", async () => {
    mockGetScript.mockResolvedValue(script({ schedule_enabled: false }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText("Scheduled")).not.toBeInTheDocument();
  });

  it("renders the description", async () => {
    renderPlanDetail();
    expect(
      await screen.findByText("Tracks dark vessels"),
    ).toBeInTheDocument();
  });

  it("renders a human-readable schedule with timezone and enabled state", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText(/At 12:00/)).toBeInTheDocument();
    expect(screen.getByText("(UTC)")).toBeInTheDocument();
    expect(screen.getByText("enabled")).toBeInTheDocument();
  });

  it("falls back to the raw cron when it cannot be parsed", async () => {
    mockGetScript.mockResolvedValue(script({ cron_schedule: "not a cron" }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText("not a cron")).toBeInTheDocument();
  });

  it("renders the sdk scopes", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText("SDK Access")).toBeInTheDocument();
    expect(screen.getByText("data")).toBeInTheDocument();
    expect(screen.getByText("catalog")).toBeInTheDocument();
  });

  it("renders editable controls with the saved parameter defaults", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText("Parameters")).toBeInTheDocument();
    expect(screen.getByText("region")).toBeInTheDocument();
    expect(screen.getByLabelText("Parameter region")).toHaveValue("eu-west-1");
    expect(screen.getByText("limit")).toBeInTheDocument();
    expect(screen.getByLabelText("Parameter limit")).toHaveValue(100);
  });

  it("renders the code in a preformatted block", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText("Code")).toBeInTheDocument();
    expect(
      screen.getByText(/data\.sources\.usa_wildfires/),
    ).toBeInTheDocument();
  });

  it("calls closePlan when the back button is clicked", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    const back = screen.getByLabelText("ArrowLeft").closest("button")!;
    await userEvent.click(back);
    expect(closePlanSpy).toHaveBeenCalledTimes(1);
  });

  it("omits optional sections when the script has none", async () => {
    mockGetScript.mockResolvedValue(
      script({
        description: "",
        params: {},
        sdk_scopes: [],
        cron_schedule: null,
      }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText("SDK Access")).not.toBeInTheDocument();
    expect(screen.queryByText("Parameters")).not.toBeInTheDocument();
    // Schedule is ALWAYS shown now — an unscheduled plan must be schedulable
    // from the viewport, not only through chat, so it offers the CTA instead of
    // hiding the section.
    expect(screen.getByText("Schedule")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /set a schedule/i }),
    ).toBeInTheDocument();
    // Code is always shown
    await waitFor(() =>
      expect(screen.getByText("Code")).toBeInTheDocument(),
    );
  });

  it("shows the server-computed next run when scheduled", async () => {
    mockGetScript.mockResolvedValue(
      script({ next_run_at: "2099-01-01T09:00:00Z" }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText(/Next run:/)).toBeInTheDocument();
  });

  it("renders the plain-English 'What this does' steps from the backend", async () => {
    mockGetScript.mockResolvedValue(
      script({ steps: ["Fetch data from usa_wildfires", "Run a SQL query"] }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.getByText("What this does")).toBeInTheDocument();
    expect(screen.getByText("Fetch data from usa_wildfires")).toBeInTheDocument();
    expect(screen.getByText("Run a SQL query")).toBeInTheDocument();
  });

  it("omits the steps section when the backend returns none", async () => {
    mockGetScript.mockResolvedValue(script({ steps: [] }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText("What this does")).not.toBeInTheDocument();
  });

  it("resets interactive state when switching scripts", async () => {
    mockGetScript.mockImplementation(async (id: string) =>
      id === "script-2"
        ? script({
            id: "script-2",
            name: "Earthquake Script",
            cron_schedule: "15 8 * * *",
          })
        : script(),
    );
    const view = renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(await screen.findByText("Run completed")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Change$/ }));
    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    expect(
      screen.getByRole("button", { name: /Save schedule/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("Delete this script?")).toBeInTheDocument();

    view.rerender(
      <PlanDetail activePlanId="script-2" closePlan={closePlanSpy} />,
    );
    await screen.findByText("Earthquake Script");

    expect(screen.queryByText("Run completed")).not.toBeInTheDocument();
    expect(screen.queryByText("Delete this script?")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Save schedule/ }),
    ).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Change$/ }));
    expect(
      screen.getByRole("radio", { name: "Every day" }),
    ).toHaveAttribute("aria-checked", "true");
    expect(screen.getByLabelText("Time of day")).toHaveValue("08:15");
  });
});

// ---------------------------------------------------------------------------
// Run-now / Delete controls + run history (backend-owned; UI just calls tools)
// ---------------------------------------------------------------------------

describe("PlanDetail actions and run history", () => {
  it("Run now queues the script fire-and-forget", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(mockExecuteScript).toHaveBeenCalledWith("script-1", {
      region: "eu-west-1",
      limit: 100,
    });
  });

  it("submits edited string, number, boolean, and JSON parameters", async () => {
    mockGetScript.mockResolvedValue(
      script({
        params: {
          region: "eu-west-1",
          limit: 100,
          enabled: false,
          filters: { severity: 3 },
        },
      }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.clear(screen.getByLabelText("Parameter region"));
    await userEvent.type(screen.getByLabelText("Parameter region"), "us-east-1");
    await userEvent.clear(screen.getByLabelText("Parameter limit"));
    await userEvent.type(screen.getByLabelText("Parameter limit"), "25");
    await userEvent.click(screen.getByLabelText("Parameter enabled"));
    fireEvent.change(screen.getByLabelText("Parameter filters"), {
      target: { value: '{"severity":5}' },
    });
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));

    expect(mockExecuteScript).toHaveBeenCalledWith("script-1", {
      region: "us-east-1",
      limit: 25,
      enabled: true,
      filters: { severity: 5 },
    });
  });

  it("disables Run now while a JSON parameter is invalid", async () => {
    mockGetScript.mockResolvedValue(
      script({ params: { filters: { severity: 3 } } }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    fireEvent.change(screen.getByLabelText("Parameter filters"), {
      target: { value: "{bad" },
    });

    expect(screen.getByText("Enter valid JSON")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Run now/ })).toBeDisabled();
    expect(mockExecuteScript).not.toHaveBeenCalled();
  });

  it("Delete requires a second confirmation before invoking DeleteScript", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    // First click only arms the confirmation — no tool call yet.
    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    expect(screen.getByText("Delete this script?")).toBeInTheDocument();
    expect(mockDeleteScript).not.toHaveBeenCalled();
    // Confirming deletes and returns to the list.
    await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));
    await waitFor(() =>
      expect(mockDeleteScript).toHaveBeenCalledWith("script-1"),
    );
    await waitFor(() => expect(closePlanSpy).toHaveBeenCalled());
  });

  it("locks the confirm button while the delete is in flight", async () => {
    // A second Confirm click would issue a second DeleteScript for a row that is
    // already going away.
    mockDeleteScript.mockImplementation(() => new Promise(() => {}));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));

    const confirm = await screen.findByRole("button", { name: /Deleting…/ });
    expect(confirm).toBeDisabled();
    expect(mockDeleteScript).toHaveBeenCalledTimes(1);
    // Backing out mid-flight is disabled too, so the confirmation cannot be
    // dismissed while the delete it armed is still running.
    expect(screen.getByRole("button", { name: /Cancel/ })).toBeDisabled();
  });

  it("Cancel dismisses the delete confirmation without deleting", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    await userEvent.click(screen.getByRole("button", { name: /Cancel/ }));
    expect(screen.queryByText("Delete this script?")).not.toBeInTheDocument();
    expect(mockDeleteScript).not.toHaveBeenCalled();
    // The plain Delete button is back.
    expect(screen.getByRole("button", { name: /Delete/ })).toBeInTheDocument();
  });

  it("renders the recent run history for the script", async () => {
    mockListExecutions.mockResolvedValue({
      items: [
        {
          id: "exec-1",
          status: "completed",
          started_at: "2026-07-01T00:00:00Z",
          duration_ms: 4200,
          script_id: "script-1",
        },
      ],
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(await screen.findByText("Recent runs")).toBeInTheDocument();
    expect(await screen.findByText("completed")).toBeInTheDocument();
    // It queried entmoot filtered by this script id.
    expect(mockListExecutions).toHaveBeenCalledWith(
      expect.objectContaining({ scriptId: "script-1" }),
    );
  });

  it("shows an empty-runs hint when the script has never run", async () => {
    mockListExecutions.mockResolvedValue({ items: [] });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(await screen.findByText(/No runs yet/)).toBeInTheDocument();
  });

  it("formats run duration and timestamp across their ranges (and unknown status)", async () => {
    mockListExecutions.mockResolvedValue({
      items: [
        // sub-second → "Nms"; unknown status → falls back to the neutral colour
        {
          id: "r-ms",
          status: "weird",
          started_at: "2026-07-01T00:00:00Z",
          duration_ms: 250,
        },
        // seconds → "N.Ns"
        {
          id: "r-s",
          status: "completed",
          started_at: "2026-07-01T00:00:00Z",
          duration_ms: 4200,
        },
        // minutes → "Nm"
        {
          id: "r-m",
          status: "completed",
          started_at: "2026-07-01T00:00:00Z",
          duration_ms: 180000,
        },
        // no duration and an unparseable/absent timestamp → "" and "—"
        {
          id: "r-none",
          status: "running",
          started_at: null,
          duration_ms: null,
        },
      ],
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(await screen.findByText("250ms")).toBeInTheDocument();
    expect(screen.getByText("4.2s")).toBeInTheDocument();
    expect(screen.getByText("3m")).toBeInTheDocument();
    // Unparseable/absent timestamp renders the em-dash placeholder.
    expect(screen.getByText("—")).toBeInTheDocument();
    // Unknown status still renders its label (with the neutral colour class).
    expect(screen.getByText("weird")).toBeInTheDocument();
  });

  it("shows a Starting… label while a run is being submitted", async () => {
    let resolveRun!: (v: unknown) => void;
    mockExecuteScript.mockImplementation(
      () => new Promise((r) => (resolveRun = r)),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(await screen.findByText("Starting…")).toBeInTheDocument();
    resolveRun({});
    expect(await screen.findByText("Run submitted")).toBeInTheDocument();
  });

  it("shows a run submission error", async () => {
    mockExecuteScript.mockRejectedValue(new Error("Run service unavailable"));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Run service unavailable",
    );
  });

  it("keeps delete confirmation open and shows deletion errors", async () => {
    mockDeleteScript.mockRejectedValue(new Error("Delete was rejected"));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Delete was rejected",
    );
    expect(screen.getByText("Delete this script?")).toBeInTheDocument();
    expect(closePlanSpy).not.toHaveBeenCalled();
  });

  it("renders with no Parameters section when params is null", async () => {
    mockGetScript.mockResolvedValue(script({ params: null }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText("Parameters")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Parameter values and their stored defaults
//
// A draft only reaches the run it launches, so a scheduled script's thresholds
// are whatever is STORED — the viewport has to show those values and be able to
// write them back, or chat is the only way to change them.
// ---------------------------------------------------------------------------

describe("PlanDetail parameters", () => {
  it("shows the value of every stored parameter — number, string, boolean, null, array, and nested object", async () => {
    mockGetScript.mockResolvedValue(
      script({
        params: {
          ref_lat: -20.0,
          basin: "deepquakes",
          notify: true,
          operator: null,
          bbox: [1, 2, 3, 4],
          filters: { severity: { min: 3 } },
        },
      }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    expect(screen.getByLabelText("Parameter ref_lat")).toHaveValue(-20);
    expect(screen.getByLabelText("Parameter basin")).toHaveValue("deepquakes");
    expect(screen.getByLabelText("Parameter notify")).toBeChecked();
    expect(screen.getByLabelText("Parameter operator")).toHaveValue("null");
    expect(screen.getByLabelText("Parameter bbox")).toHaveValue("[1,2,3,4]");
    expect(screen.getByLabelText("Parameter filters")).toHaveValue(
      '{"severity":{"min":3}}',
    );
  });

  it("offers no save affordance until a value is edited", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(
      screen.queryByRole("button", { name: /Save defaults/ }),
    ).not.toBeInTheDocument();
  });

  it("writes edited values back as the script's stored defaults", async () => {
    const stored = script();
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.clear(screen.getByLabelText("Parameter limit"));
    await userEvent.type(screen.getByLabelText("Parameter limit"), "25");
    await userEvent.click(
      screen.getByRole("button", { name: /Save defaults/ }),
    );

    // Content-only write: every other field goes back unchanged, and the
    // schedule endpoint is not involved, so a live cron survives the save.
    expect(mockSaveScript).toHaveBeenCalledWith({
      id: stored.id,
      name: stored.name,
      description: stored.description,
      code: stored.code,
      params: { region: "eu-west-1", limit: 25 },
      version: stored.version,
      provenance: null,
    });
    expect(mockSetScriptSchedule).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /Save defaults/ }),
      ).not.toBeInTheDocument(),
    );
  });

  it("locks the save and revert controls while the write is in flight", async () => {
    // Reverting mid-write would leave the fields showing the old values while the
    // new ones are already being stored.
    mockSaveScript.mockImplementation(() => new Promise(() => {}));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.clear(screen.getByLabelText("Parameter limit"));
    await userEvent.type(screen.getByLabelText("Parameter limit"), "25");
    await userEvent.click(
      screen.getByRole("button", { name: /Save defaults/ }),
    );

    expect(await screen.findByRole("button", { name: /Saving…/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Revert/ })).toBeDisabled();
    expect(mockSaveScript).toHaveBeenCalledTimes(1);
  });

  it("renders a parameter with no stored value as an empty field", async () => {
    // A missing value must not surface as the string "undefined", which the user
    // would then unknowingly save back as the default.
    mockGetScript.mockResolvedValue(script({ params: { threshold: undefined } }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    expect(screen.getByLabelText("Parameter threshold")).toHaveValue("");
  });

  it("reverts unsaved edits to the stored defaults", async () => {
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.clear(screen.getByLabelText("Parameter limit"));
    await userEvent.type(screen.getByLabelText("Parameter limit"), "25");
    await userEvent.click(screen.getByRole("button", { name: /Revert/ }));

    expect(screen.getByLabelText("Parameter limit")).toHaveValue(100);
    expect(
      screen.queryByRole("button", { name: /Save defaults/ }),
    ).not.toBeInTheDocument();
    expect(mockSaveScript).not.toHaveBeenCalled();
  });

  it("blocks the save while a parameter value is invalid", async () => {
    mockGetScript.mockResolvedValue(
      script({ params: { filters: { severity: 3 } } }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    fireEvent.change(screen.getByLabelText("Parameter filters"), {
      target: { value: "{bad" },
    });

    expect(
      screen.getByRole("button", { name: /Save defaults/ }),
    ).toBeDisabled();
    expect(mockSaveScript).not.toHaveBeenCalled();
  });

  it("surfaces a failed save and keeps the edit", async () => {
    mockSaveScript.mockRejectedValue(new Error("Params were rejected"));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.clear(screen.getByLabelText("Parameter limit"));
    await userEvent.type(screen.getByLabelText("Parameter limit"), "25");
    await userEvent.click(
      screen.getByRole("button", { name: /Save defaults/ }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Params were rejected",
    );
    expect(screen.getByLabelText("Parameter limit")).toHaveValue(25);
  });
});

// ---------------------------------------------------------------------------
// Turning a schedule OFF (without deleting the script)
// ---------------------------------------------------------------------------

describe("PlanDetail schedule toggle", () => {
  it("offers a Turn off control for an enabled schedule and clears the cron", async () => {
    // Deleting the script used to be the ONLY way to stop a recurring run.
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Turn off/ }));
    await waitFor(() =>
      expect(mockSetScriptSchedule).toHaveBeenCalledWith("script-1", null),
    );
  });

  it("locks the Turn off control while the unschedule is in flight", async () => {
    mockSetScriptSchedule.mockImplementation(() => new Promise(() => {}));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Turn off/ }));

    expect(
      await screen.findByRole("button", { name: /Turning off…/ }),
    ).toBeDisabled();
    expect(mockSetScriptSchedule).toHaveBeenCalledTimes(1);
  });

  it("hides the Turn off control when the schedule is already disabled", async () => {
    mockGetScript.mockResolvedValue(script({ schedule_enabled: false }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(
      screen.queryByRole("button", { name: /Turn off/ }),
    ).not.toBeInTheDocument();
  });

  it("shows an unschedule error without hiding the current schedule", async () => {
    mockSetScriptSchedule.mockRejectedValue(
      new Error("Schedule could not be disabled"),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Turn off/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Schedule could not be disabled",
    );
    expect(screen.getByText("enabled")).toBeInTheDocument();
  });

  it("keeps the editor open and shows schedule-save errors", async () => {
    mockSetScriptSchedule.mockRejectedValue(new Error("Cron was rejected"));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Change/ }));
    await userEvent.click(screen.getByRole("button", { name: /Save schedule/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Cron was rejected",
    );
    expect(
      screen.getByRole("button", { name: /Save schedule/ }),
    ).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Run-now follows the launched run to a terminal status
// ---------------------------------------------------------------------------

describe("PlanDetail launched-run status", () => {
  it("follows the launched run and reports the terminal status", async () => {
    // ExecuteScript is submit-and-return, so the action bar must POLL the run's
    // status — a bare "Run started" would never change (the reported bug).
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));

    expect(await screen.findByText("Run completed")).toBeInTheDocument();
    // It polled the execution id parsed out of the tool result.
    expect(mockGetExecutionStatus).toHaveBeenCalledWith("exec-new");
  });

  it("shows a running state until the run reaches a terminal status", async () => {
    mockGetExecutionStatus.mockResolvedValue({
      execution_id: "exec-new",
      status: "running",
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(await screen.findByText(/Running/)).toBeInTheDocument();
    expect(screen.queryByText("Run completed")).not.toBeInTheDocument();
  });

  it("surfaces a failed run as failed, not as started", async () => {
    mockGetExecutionStatus.mockResolvedValue({
      execution_id: "exec-new",
      status: "failed",
      error: "Traceback ...\nKeyError: 'mag'",
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(await screen.findByText("Run failed")).toBeInTheDocument();
  });

  it("degrades to 'Run submitted' when the response carries no execution id", async () => {
    mockExecuteScript.mockResolvedValue({});
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(screen.getByRole("button", { name: /Run now/ }));
    expect(await screen.findByText("Run submitted")).toBeInTheDocument();
    // Nothing to poll — we never claim an outcome we can't observe.
    expect(mockGetExecutionStatus).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Clicking a run shows that run's results / logs
// ---------------------------------------------------------------------------

describe("PlanDetail run detail", () => {
  const runRow = {
    id: "exec-1",
    status: "completed",
    started_at: "2026-07-01T00:00:00Z",
    duration_ms: 4200,
    script_id: "script-1",
  };

  it("expands a run row and shows the ACTUAL result rows, not just a name", async () => {
    // "Datasets produced: SQL Query Result" is useless to an analyst — the run
    // detail must render the real numbers from the produced dataset.
    mockListExecutions.mockResolvedValue({ items: [runRow] });
    mockGetExecution.mockResolvedValue({
      id: "exec-1",
      status: "completed",
      started_at: "2026-07-01T00:00:00Z",
      completed_at: "2026-07-01T00:00:04Z",
      duration_ms: 4200,
      output_message: {
        content: "wrote 1 dataset: 508 rows",
        output_refs: [{ id: "ds-9", title: "quake counts" }],
      },
    });
    mockGetDatasetData.mockResolvedValue({
      dataset_id: "ds-9",
      structure: "table",
      is_spatial: false,
      data: [
        { bucket: 2, n: 216 },
        { bucket: 3, n: 87 },
      ],
      pagination: { limit: 100, offset: 0, count: 2, has_more: false },
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    // Collapsed by default — the detail only loads on click.
    expect(screen.queryByText(/wrote 1 dataset/)).not.toBeInTheDocument();

    await userEvent.click(await screen.findByRole("button", { name: /completed/ }));

    expect(await screen.findByText(/wrote 1 dataset: 508 rows/)).toBeInTheDocument();
    // The real values are rendered as a table (columns + cells).
    expect(await screen.findByText("bucket")).toBeInTheDocument();
    expect(screen.getByText("216")).toBeInTheDocument();
    expect(screen.getByText("87")).toBeInTheDocument();
    expect(screen.getByText("2 rows")).toBeInTheDocument();
    expect(mockGetExecution).toHaveBeenCalledWith("exec-1");
    // It fetched the terminal output's data.
    expect(mockGetDatasetData).toHaveBeenCalledWith("ds-9");
  });

  it("previews the LAST produced dataset and lets you pick another", async () => {
    // A script that persists several datasets: default to the terminal result
    // (what the user asked for), with the intermediates one click away.
    mockListExecutions.mockResolvedValue({ items: [runRow] });
    mockGetExecution.mockResolvedValue({
      id: "exec-1",
      status: "completed",
      output_message: {
        output_refs: [
          { id: "ds-raw", title: "usgs_seismic_data" },
          { id: "ds-final", title: "SQL Query Result" },
        ],
      },
    });
    mockGetDatasetData.mockImplementation(async (id: string) => ({
      dataset_id: id,
      structure: "table",
      is_spatial: false,
      data:
        id === "ds-final" ? [{ n: 508 }] : [{ mag: 4.2, place: "somewhere" }],
      pagination: { limit: 100, offset: 0, count: 1, has_more: false },
    }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(await screen.findByRole("button", { name: /completed/ }));

    // Terminal output previewed by default.
    expect(await screen.findByText("508")).toBeInTheDocument();
    expect(mockGetDatasetData).toHaveBeenCalledWith("ds-final");

    // Switching to the intermediate shows ITS rows.
    await userEvent.click(
      screen.getByRole("button", { name: "usgs_seismic_data" }),
    );
    expect(await screen.findByText("somewhere")).toBeInTheDocument();
  });

  it("says so when a produced dataset has no rows", async () => {
    mockListExecutions.mockResolvedValue({ items: [runRow] });
    mockGetExecution.mockResolvedValue({
      id: "exec-1",
      status: "completed",
      output_message: {
        output_refs: [{ id: "ds-empty", title: "empty result" }],
      },
    });
    mockGetDatasetData.mockResolvedValue({
      dataset_id: "ds-empty",
      structure: "table",
      is_spatial: false,
      data: [],
      pagination: { limit: 100, offset: 0, count: 0, has_more: false },
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(await screen.findByRole("button", { name: /completed/ }));
    expect(await screen.findByText(/no rows to preview/)).toBeInTheDocument();
  });

  it("previews a spatial output's attribute rows (GeoJSON features)", async () => {
    mockListExecutions.mockResolvedValue({ items: [runRow] });
    mockGetExecution.mockResolvedValue({
      id: "exec-1",
      status: "completed",
      output_message: {
        output_refs: [{ id: "ds-geo", title: "hurricanes" }],
      },
    });
    mockGetDatasetData.mockResolvedValue({
      dataset_id: "ds-geo",
      structure: "feature_collection",
      is_spatial: true,
      data: {
        type: "FeatureCollection",
        features: [
          { type: "Feature", properties: { storm: "Ida", cat: 4 }, geometry: null },
        ],
      },
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(await screen.findByRole("button", { name: /completed/ }));
    expect(await screen.findByText("Ida")).toBeInTheDocument();
    expect(screen.getByText("storm")).toBeInTheDocument();
  });

  it("shows the error traceback for a failed run", async () => {
    mockListExecutions.mockResolvedValue({
      items: [{ ...runRow, id: "exec-bad", status: "failed" }],
    });
    mockGetExecution.mockResolvedValue({
      id: "exec-bad",
      status: "failed",
      error: "Traceback (most recent call last):\nKeyError: 'mag'",
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(await screen.findByRole("button", { name: /failed/ }));
    expect(await screen.findByText(/KeyError: 'mag'/)).toBeInTheDocument();
  });

  it("collapses the run again on a second click", async () => {
    mockListExecutions.mockResolvedValue({ items: [runRow] });
    mockGetExecution.mockResolvedValue({
      id: "exec-1",
      status: "completed",
      output_message: { content: "some output" },
    });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    const row = await screen.findByRole("button", { name: /completed/ });
    await userEvent.click(row);
    expect(await screen.findByText("some output")).toBeInTheDocument();
    await userEvent.click(row);
    await waitFor(() =>
      expect(screen.queryByText("some output")).not.toBeInTheDocument(),
    );
  });
});

// ---------------------------------------------------------------------------
// The dataflow diagram (server-computed graph; UI only renders)
// ---------------------------------------------------------------------------

describe("PlanDetail flow diagram", () => {
  it("renders the Flow diagram when the backend supplies a graph", async () => {
    mockGetScript.mockResolvedValue(
      script({
        graph: {
          nodes: [
            {
              id: "n1",
              label: "Fetch data from usa_wildfires",
              kind: "source",
              call: "data.sources",
              line: 1,
            },
            {
              id: "n2",
              label: "Run a SQL query",
              kind: "transform",
              call: "analytics.sql",
              line: 2,
            },
          ],
          edges: [{ source: "n1", target: "n2" }],
        },
      }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(await screen.findByText("Flow")).toBeInTheDocument();
    expect(screen.getByTestId("script-graph")).toBeInTheDocument();
  });

  it("omits the Flow section when the graph is empty", async () => {
    mockGetScript.mockResolvedValue(script({ graph: { nodes: [], edges: [] } }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText("Flow")).not.toBeInTheDocument();
    expect(screen.queryByTestId("script-graph")).not.toBeInTheDocument();
  });

  it("omits the Flow section when the backend sends no graph at all", async () => {
    mockGetScript.mockResolvedValue(script({ graph: undefined }));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText("Flow")).not.toBeInTheDocument();
  });
});

describe("schedule editing from the viewport", () => {
  it("schedules an unscheduled plan in the VIEWER's timezone", async () => {
    // The bug this guards: a new schedule pinned to UTC while next_run_at renders
    // in local time, so "every day at 09:00" sat beside a next run of 02:00.
    mockGetScript.mockResolvedValue(
      script({ cron_schedule: null, schedule_enabled: false }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.click(
      screen.getByRole("button", { name: /set a schedule/i }),
    );
    await userEvent.click(screen.getByRole("radio", { name: "Every weekday" }));
    await userEvent.click(
      screen.getByRole("button", { name: /save schedule/i }),
    );

    expect(mockSetScriptSchedule).toHaveBeenCalledWith(
      "script-1",
      "0 9 * * 1-5",
      Intl.DateTimeFormat().resolvedOptions().timeZone,
    );
  });

  it("changes an existing schedule, keeping ITS stored timezone", async () => {
    // An existing schedule's zone is authoritative — re-saving must not silently
    // migrate it to whatever zone the current viewer happens to sit in.
    mockGetScript.mockResolvedValue(
      script({ cron_schedule: "0 12 * * *", schedule_timezone: "Asia/Tokyo" }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.click(screen.getByRole("button", { name: /^change$/i }));
    await userEvent.click(
      screen.getByRole("radio", { name: /every few minutes/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /save schedule/i }),
    );

    // An existing schedule's zone is passed back verbatim as the 3rd argument.
    expect(mockSetScriptSchedule).toHaveBeenCalledWith(
      "script-1",
      expect.any(String),
      "Asia/Tokyo",
    );
  });

  it("closes the editor once the schedule is saved", async () => {
    mockSetScriptSchedule.mockResolvedValue({});
    mockGetScript.mockResolvedValue(
      script({ cron_schedule: null, schedule_enabled: false }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.click(
      screen.getByRole("button", { name: /set a schedule/i }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /save schedule/i }),
    );

    // Only a successful save closes it — a failure keeps the form for a retry.
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /save schedule/i }),
      ).not.toBeInTheDocument(),
    );
  });

  it("names the timezone next to the next run so the two can't contradict", async () => {
    mockGetScript.mockResolvedValue(
      script({ next_run_at: "2099-01-01T09:00:00Z" }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    expect(screen.getByText(new RegExp(`Next run:.*\\(${tz}\\)`))).toBeInTheDocument();
  });

  it("cancels editing without scheduling anything", async () => {
    mockGetScript.mockResolvedValue(
      script({ cron_schedule: null, schedule_enabled: false }),
    );
    renderPlanDetail();
    await screen.findByText("Vessel Plan");

    await userEvent.click(
      screen.getByRole("button", { name: /set a schedule/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
    expect(mockExecuteScript).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: /set a schedule/i }),
    ).toBeInTheDocument();
  });
});

describe("action error surfacing", () => {
  /**
   * A failed write must say WHY. The client surfaces errors in several shapes —
   * a real Error, a FastAPI `{detail}`, a bare `{message}` — and an
   * unrecognized shape must still produce a human sentence rather than
   * "[object Object]" or silence. Each shape is a separate branch.
   */
  const runNow = () => screen.getByRole("button", { name: /Run now/ });

  it("shows an Error's message", async () => {
    mockGetScript.mockResolvedValue(script());
    mockExecuteScript.mockRejectedValue(new Error("run failed upstream"));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(runNow());
    expect(
      await screen.findByText(/run failed upstream/),
    ).toBeInTheDocument();
  });

  it("prefers a FastAPI detail field", async () => {
    mockGetScript.mockResolvedValue(script());
    mockExecuteScript.mockRejectedValue({ detail: "No execute grant" });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(runNow());
    expect(await screen.findByText(/No execute grant/)).toBeInTheDocument();
  });

  it("falls back to a bare message field", async () => {
    mockGetScript.mockResolvedValue(script());
    mockExecuteScript.mockRejectedValue({ message: "upstream unavailable" });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(runNow());
    expect(await screen.findByText(/upstream unavailable/)).toBeInTheDocument();
  });

  it("uses the fallback sentence for an unrecognized shape", async () => {
    // A blank-string Error, a non-object, and an object with no usable field all
    // land here — the user still gets a sentence, never "[object Object]".
    mockGetScript.mockResolvedValue(script());
    mockExecuteScript.mockRejectedValue({ code: 500 });
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(runNow());
    expect(
      await screen.findByText(/Failed to start the run/),
    ).toBeInTheDocument();
  });

  it("uses the fallback when an Error carries only whitespace", async () => {
    mockGetScript.mockResolvedValue(script());
    mockExecuteScript.mockRejectedValue(new Error("   "));
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    await userEvent.click(runNow());
    expect(
      await screen.findByText(/Failed to start the run/),
    ).toBeInTheDocument();
  });

  it("shows nothing before any action has failed", async () => {
    mockGetScript.mockResolvedValue(script());
    renderPlanDetail();
    await screen.findByText("Vessel Plan");
    expect(screen.queryByText(/Failed to start the run/)).not.toBeInTheDocument();
  });
});

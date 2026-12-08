/**
 * Tests for components/viewports/plan/plan-list.tsx
 *
 * PlanList({ openPlan }) renders the workspace's scripts (from usePlanList,
 * which hits client.xylem.listScripts) as a searchable list:
 *
 * 1. While loading it shows "Loading scripts..."; on error "Failed to load
 *    scripts"; with no scripts "No scripts in this workspace".
 * 2. Each row shows its name (falling back to "Untitled Script").
 * 3. Clicking a row calls openPlan(script.id).
 * 4. Rows are filterable via the search box against name+description; a
 *    non-matching search shows the empty-search message.
 * 5. Cards show explicit "Scheduled"/"Not scheduled" state.
 * 5b. Order is by SOONEST NEXT RUN with unscheduled plans last, and the
 *     cards/table toggle preserves it.
 * 6. Meta row: a human-readable cron description when cron_schedule is set
 *    (falling back to the raw cron string when unparseable), the last-run
 *    date when last_run_at is set, and the description.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PlanList } from "@/components/viewports/plan/plan-list";

// The shared lucide-react mock is missing the Calendar icon this component
// uses. Extend it with a Proxy fallback.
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

const mockListScripts = jest.fn();

const mockClient = {
  workspace: "ws-1" as string | null,
  entmoot: {
    listScripts: (...args: unknown[]) => mockListScripts(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

interface FixtureScript {
  id: string;
  name?: string;
  description?: string;
  cron_schedule?: string | null;
  schedule_enabled?: boolean;
  schedule_timezone?: string;
  last_run_at?: string | null;
  next_run_at?: string | null;
}

function script(
  overrides: Partial<FixtureScript> & { id: string },
): FixtureScript {
  return {
    name: "Untitled",
    description: "",
    cron_schedule: null,
    schedule_enabled: false,
    schedule_timezone: "UTC",
    last_run_at: null,
    next_run_at: null,
    ...overrides,
  };
}

function setScripts(items: FixtureScript[]) {
  mockListScripts.mockResolvedValue(items);
}

const openPlan = jest.fn();

function renderPlanList() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <PlanList openPlan={openPlan} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockClient.workspace = "ws-1";
  setScripts([]);
});

describe("PlanList states", () => {
  it("shows the loading message while scripts are fetching", async () => {
    let resolve!: (v: unknown) => void;
    mockListScripts.mockReturnValue(new Promise((r) => (resolve = r)));
    renderPlanList();
    expect(screen.getByText("Loading scripts...")).toBeInTheDocument();
    resolve([script({ id: "s1", name: "Alpha" })]);
    expect(await screen.findByText("Alpha")).toBeInTheDocument();
  });

  it("shows an error state when the fetch fails", async () => {
    mockListScripts.mockRejectedValue(new Error("boom"));
    renderPlanList();
    expect(
      await screen.findByText("Failed to load scripts"),
    ).toBeInTheDocument();
  });

  it("shows the workspace-specific empty message with no scripts", async () => {
    renderPlanList();
    expect(
      await screen.findByText("No scripts in this workspace"),
    ).toBeInTheDocument();
  });

  it("shows the empty state before a workspace has resolved", async () => {
    // The query is disabled without a workspace, so it is neither loading nor
    // errored and its data is undefined — the list must render empty, not throw.
    mockClient.workspace = null;
    renderPlanList();
    expect(
      await screen.findByText("No scripts in this workspace"),
    ).toBeInTheDocument();
    expect(mockListScripts).not.toHaveBeenCalled();
  });
});

describe("PlanList rows", () => {
  it("titles rows by name, then a fallback", async () => {
    setScripts([
      script({ id: "s1", name: "Named Script" }),
      script({ id: "s2", name: "" }),
    ]);
    renderPlanList();
    expect(await screen.findByText("Named Script")).toBeInTheDocument();
    expect(screen.getByText("Untitled Script")).toBeInTheDocument();
  });

  it("opens a script by id when its row is clicked", async () => {
    setScripts([
      script({ id: "s1", name: "Alpha" }),
      script({ id: "s2", name: "Beta" }),
    ]);
    renderPlanList();
    await userEvent.click(await screen.findByText("Beta"));
    expect(openPlan).toHaveBeenCalledTimes(1);
    expect(openPlan).toHaveBeenCalledWith("s2");
  });

  it("filters rows by search text across name/description", async () => {
    setScripts([
      script({ id: "s1", name: "Vessel Watch", description: "maritime" }),
      script({ id: "s2", name: "Crop Health", description: "agriculture" }),
    ]);
    renderPlanList();
    await screen.findByText("Vessel Watch");

    const search = screen.getByPlaceholderText("Search scripts...");
    await userEvent.type(search, "agricul");
    expect(screen.getByText("Crop Health")).toBeInTheDocument();
    expect(screen.queryByText("Vessel Watch")).not.toBeInTheDocument();

    await userEvent.clear(search);
    await userEvent.type(search, "zzz-no-match");
    expect(
      screen.getByText("No scripts match your search"),
    ).toBeInTheDocument();
  });

  it("excludes a script with neither name nor description from a search", async () => {
    // An agent-saved script can arrive with both fields blank; searching must
    // simply not match it rather than fail on the missing text.
    setScripts([
      script({ id: "s1", name: "Vessel Watch", description: "maritime" }),
      script({ id: "s2", name: "", description: "" }),
    ]);
    renderPlanList();
    await screen.findByText("Vessel Watch");
    expect(screen.getByText("Untitled Script")).toBeInTheDocument();

    await userEvent.type(
      screen.getByPlaceholderText("Search scripts..."),
      "vessel",
    );

    expect(screen.getByText("Vessel Watch")).toBeInTheDocument();
    expect(screen.queryByText("Untitled Script")).not.toBeInTheDocument();
  });
});

describe("PlanList badges and meta", () => {
  it("shows a Scheduled badge only for schedule-enabled scripts", async () => {
    setScripts([
      script({ id: "s1", name: "Scheduled Script", schedule_enabled: true }),
      script({ id: "s2", name: "Manual Script" }),
    ]);
    renderPlanList();
    await screen.findByText("Manual Script");
    // Cards carry an explicit scheduled/not-scheduled state rather than a
    // badge only on the scheduled one, so assert per-card.
    const badges = screen.getAllByText("Scheduled");
    expect(badges).toHaveLength(1);
    const scheduledCard = screen
      .getByText("Scheduled Script")
      .closest("button")!;
    const manualCard = screen.getByText("Manual Script").closest("button")!;
    expect(scheduledCard).toContainElement(badges[0]);
    expect(manualCard).not.toContainElement(badges[0]);
    expect(manualCard).toHaveTextContent("Not scheduled");
  });

  it("renders a human-readable cron schedule", async () => {
    setScripts([
      script({ id: "s1", name: "Cron Script", cron_schedule: "0 12 * * *" }),
    ]);
    renderPlanList();
    await screen.findByText("Cron Script");
    expect(screen.getByText(/At 12:00/)).toBeInTheDocument();
  });

  it("falls back to the raw cron string when it cannot be parsed", async () => {
    setScripts([
      script({ id: "s1", name: "Broken Cron", cron_schedule: "not a cron" }),
    ]);
    renderPlanList();
    await screen.findByText("Broken Cron");
    expect(screen.getByText("not a cron")).toBeInTheDocument();
  });

  it("shows the last-run date when last_run_at is set", async () => {
    setScripts([
      script({
        id: "s1",
        name: "Ran Script",
        last_run_at: "2026-07-01T00:00:00Z",
      }),
    ]);
    renderPlanList();
    await screen.findByText("Ran Script");
    expect(screen.getByText(/last run/)).toBeInTheDocument();
  });

  it("exposes the description as a tooltip, not inline text", async () => {
    setScripts([
      script({ id: "s1", name: "Descr Script", description: "Tracks vessels" }),
    ]);
    renderPlanList();
    // Kept OFF the card body so a long description can't stretch the card
    // horizontally — cards must stay card-shaped and pack side by side.
    const card = (await screen.findByText("Descr Script")).closest("button")!;
    expect(card).toHaveAttribute("title", "Tracks vessels");
    expect(card).not.toHaveTextContent("Tracks vessels");
  });

  it("shows the next-run date when next_run_at is set", async () => {
    setScripts([
      script({
        id: "s1",
        name: "Scheduled Script",
        schedule_enabled: true,
        cron_schedule: "0 9 * * *",
        next_run_at: "2099-01-01T09:00:00Z",
      }),
    ]);
    renderPlanList();
    await screen.findByText("Scheduled Script");
    // Rendered as a relative countdown ("next in 3d 4h") so an analyst can see
    // at a glance what fires soonest, rather than decoding a timestamp.
    expect(screen.getByText(/next in /)).toBeInTheDocument();
  });

  it("orders scripts by soonest next run, unscheduled last", async () => {
    // The list sorts client-side by next_run_at so the plan firing soonest is
    // the first thing you see. The backend order (most-recently-RUN first) does
    // not answer "what happens next", which is the question this viewport is
    // for. Deliberately fed in the WRONG order so a no-op sort would fail.
    setScripts([
      script({ id: "never", name: "Never Run", next_run_at: null }),
      script({ id: "later", name: "Later Run", next_run_at: "2099-01-02T09:00:00Z" }),
      script({ id: "soon", name: "Soon Run", next_run_at: "2099-01-01T09:00:00Z" }),
    ]);
    renderPlanList();
    await screen.findByText("Soon Run");
    const titles = screen.getAllByText(/Run$/).map((el) => el.textContent);
    expect(titles.indexOf("Soon Run")).toBeLessThan(titles.indexOf("Later Run"));
    // An unscheduled plan must sink to the bottom, not jump to the top as
    // epoch 0 (the bug nextRunSortKey's +Infinity guards).
    expect(titles.indexOf("Later Run")).toBeLessThan(titles.indexOf("Never Run"));
  });

  it("renders the table's last-run cell for both a run and a never-run plan", async () => {
    // The table's last_run_at ternary: a plan that has run shows a timestamp, one
    // that hasn't shows an em dash. Both arms matter — the dash is what an
    // unscheduled/never-run plan displays.
    setScripts([
      script({ id: "ran", name: "Ran Once", last_run_at: "2026-01-02T03:04:00Z" }),
      script({ id: "never", name: "Never Ran", last_run_at: null }),
    ]);
    renderPlanList();
    await screen.findByText("Ran Once");
    await userEvent.click(screen.getByTitle("Table"));

    const rows = screen.getAllByRole("row").slice(1); // drop the header
    const ranRow = rows.find((r) => r.textContent?.includes("Ran Once"))!;
    const neverRow = rows.find((r) => r.textContent?.includes("Never Ran"))!;
    expect(ranRow).toHaveTextContent(/2026/);
    expect(neverRow).toHaveTextContent("—");
  });

  it("orders equally-scheduled scripts by name so polls cannot reshuffle them", async () => {
    // Unscheduled plans all share the same sort key, so without the name
    // tie-break the list order would depend on whatever order the poll returned.
    // Fed in the wrong order, blank name first, so a no-op sort would fail.
    setScripts([
      script({ id: "blank", name: "" }),
      script({ id: "z", name: "Zebra" }),
      script({ id: "a", name: "Anchor" }),
    ]);
    renderPlanList();
    await screen.findByText("Anchor");

    const titles = screen
      .getAllByRole("button")
      .map((el) => el.textContent ?? "")
      .filter((t) => /Anchor|Zebra|Untitled Script/.test(t));
    expect(titles.findIndex((t) => t.includes("Untitled Script"))).toBe(0);
    expect(titles.findIndex((t) => t.includes("Anchor"))).toBeLessThan(
      titles.findIndex((t) => t.includes("Zebra")),
    );
  });

  it("opens a script from the table view", async () => {
    setScripts([
      script({ id: "s1", name: "Alpha" }),
      script({ id: "s2", name: "Beta" }),
    ]);
    renderPlanList();
    await screen.findByText("Alpha");
    await userEvent.click(screen.getByTitle("Table"));

    const rows = screen.getAllByRole("row").slice(1); // drop the header
    await userEvent.click(rows.find((r) => r.textContent?.includes("Beta"))!);

    expect(openPlan).toHaveBeenCalledTimes(1);
    expect(openPlan).toHaveBeenCalledWith("s2");
  });

  it("the table describes a cron and dashes an unscheduled, unnamed script", async () => {
    setScripts([
      script({ id: "s1", name: "", cron_schedule: null }),
      script({ id: "s2", name: "Cron Script", cron_schedule: "0 12 * * *" }),
    ]);
    renderPlanList();
    await screen.findByText("Untitled Script");
    await userEvent.click(screen.getByTitle("Table"));

    const rows = screen.getAllByRole("row").slice(1); // drop the header
    const blank = rows.find((r) => r.textContent?.includes("Untitled Script"))!;
    // Schedule and next-run cells: nothing to show, so an em dash, not "null".
    expect(blank.textContent).not.toMatch(/null|undefined/);
    expect(blank).toHaveTextContent("—");

    const scheduled = rows.find((r) => r.textContent?.includes("Cron Script"))!;
    expect(scheduled).toHaveTextContent(/At 12:00/);
  });

  it("switches between cards and table, keeping the next-run order", async () => {
    setScripts([
      script({ id: "later", name: "Later Run", next_run_at: "2099-01-02T09:00:00Z" }),
      script({ id: "soon", name: "Soon Run", next_run_at: "2099-01-01T09:00:00Z" }),
    ]);
    renderPlanList();
    await screen.findByText("Soon Run");

    await userEvent.click(screen.getByTitle("Table"));
    expect(screen.getByRole("table")).toBeInTheDocument();
    const rows = screen.getAllByRole("row").slice(1); // drop the header
    expect(rows[0]).toHaveTextContent("Soon Run");

    await userEvent.click(screen.getByTitle("Cards"));
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

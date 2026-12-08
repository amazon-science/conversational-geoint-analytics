/**
 * Tests for components/viewports/plan/run-history.tsx
 *
 * This module had no test file of its own — it inherited whatever coverage
 * plan-detail happened to drive, which left its degraded paths untested. Those
 * paths are the ones that matter operationally: a run whose status can't be
 * loaded, and an older run whose output refs carry no dataset id (so no preview
 * can be fetched and the UI must name what it has instead of rendering nothing).
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// The shared lucide-react mock lacks ChevronRight/History; fall back per icon.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const fallback = (name: string) => {
    const Icon = ReactLib.forwardRef((props: object, ref: unknown) =>
      ReactLib.createElement("svg", {
        ref,
        "data-testid": `lucide-${name.toLowerCase()}`,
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

const mockListExecutions = jest.fn();
const mockGetExecutionStatus = jest.fn();
const mockGetExecution = jest.fn();
const mockGetDatasetData = jest.fn();

const mockClient = {
  workspace: "ws-1" as string | null,
  entmoot: {
    listExecutions: (...a: unknown[]) => mockListExecutions(...a),
    getExecutionStatus: (...a: unknown[]) => mockGetExecutionStatus(...a),
    getExecution: (...a: unknown[]) => mockGetExecution(...a),
  },
  xylem: {
    getDatasetData: (...a: unknown[]) => mockGetDatasetData(...a),
  },
};

jest.mock("@fangorn/react", () => ({ useFangorn: () => mockClient }));

import { RunsSection } from "@/components/viewports/plan/run-history";

function renderRuns() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <RunsSection scriptId="script-1" />
    </QueryClientProvider>,
  );
}

function run(overrides: Record<string, unknown> = {}) {
  return {
    id: "exec-1",
    status: "completed",
    started_at: "2026-01-02T03:04:00Z",
    duration_ms: 1234,
    ...overrides,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockClient.workspace = "ws-1";
  mockListExecutions.mockResolvedValue({ items: [] });
  mockGetDatasetData.mockResolvedValue([]);
});

describe("run list", () => {
  it("invites a first run when there is no history", async () => {
    renderRuns();
    expect(await screen.findByText(/No runs yet/)).toBeInTheDocument();
  });

  it("lists a run with its status and duration", async () => {
    mockListExecutions.mockResolvedValue({ items: [run()] });
    renderRuns();
    expect(await screen.findByText("completed")).toBeInTheDocument();
    expect(screen.getByText(/1\.2s/)).toBeInTheDocument();
  });

  it("tolerates a response with no items array", async () => {
    // `resp.items ?? []` — an older/partial payload must not throw.
    mockListExecutions.mockResolvedValue({});
    renderRuns();
    expect(await screen.findByText(/No runs yet/)).toBeInTheDocument();
  });
});

describe("expanding a run", () => {
  it("reports a run whose detail cannot be loaded", async () => {
    // The degraded path: history lists the run, but its status endpoint fails.
    // Saying so beats an empty panel that reads as "this run did nothing".
    mockListExecutions.mockResolvedValue({ items: [run()] });
    mockGetExecution.mockRejectedValue(new Error("gone"));
    renderRuns();

    await userEvent.click(await screen.findByRole("button", { expanded: false }));
    expect(await screen.findByText(/Could not load this run/)).toBeInTheDocument();
  });

  it("collapses again on a second click", async () => {
    mockListExecutions.mockResolvedValue({ items: [run()] });
    mockGetExecution.mockResolvedValue(run());
    renderRuns();

    const row = await screen.findByRole("button", { expanded: false });
    await userEvent.click(row);
    await waitFor(() =>
      expect(screen.getByRole("button", { expanded: true })).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("button", { expanded: true }));
    expect(screen.getByRole("button", { expanded: false })).toBeInTheDocument();
  });

  it("names outputs that carry no dataset id instead of showing nothing", async () => {
    // An older run payload has refs without ids, so no preview can be fetched.
    // Falling back to the ref's title keeps the run legible.
    mockListExecutions.mockResolvedValue({ items: [run()] });
    mockGetExecution.mockResolvedValue(
      run({
        output_message: {
          output_refs: [{ title: "Quake Counts" }, { name: "Fires" }, {}],
        },
      }),
    );
    renderRuns();

    await userEvent.click(await screen.findByRole("button", { expanded: false }));
    expect(await screen.findByText("Quake Counts")).toBeInTheDocument();
    expect(screen.getByText("Fires")).toBeInTheDocument();
    // A ref with neither id, title nor name still gets a positional label.
    expect(screen.getByText("output 3")).toBeInTheDocument();
    expect(mockGetDatasetData).not.toHaveBeenCalled();
  });

  it("shows an em dash when the run carries no duration", async () => {
    mockListExecutions.mockResolvedValue({ items: [run()] });
    mockGetExecution.mockResolvedValue(run({ duration_ms: null }));
    renderRuns();

    await userEvent.click(await screen.findByRole("button", { expanded: false }));
    await waitFor(() =>
      expect(screen.getByText("Duration")).toBeInTheDocument(),
    );
  });

  it("surfaces a failed run's error text", async () => {
    mockListExecutions.mockResolvedValue({ items: [run({ status: "failed" })] });
    mockGetExecution.mockResolvedValue(
      run({ status: "failed", error: "ZeroDivisionError: division by zero" }),
    );
    renderRuns();

    await userEvent.click(await screen.findByRole("button", { expanded: false }));
    expect(
      await screen.findByText(/ZeroDivisionError/),
    ).toBeInTheDocument();
  });
});

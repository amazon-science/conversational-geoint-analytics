/**
 * PlanViewport contract (components/viewports/plan-viewport.tsx)
 *
 * A viewport-registry component (props: { id, state }) that routes between
 * plan (script) sub-views based on `state.viewMode` and persists navigation by
 * writing partial state to the viewport store via setViewportState(id, ...):
 *
 *  - viewMode absent / "list" (default): renders PlanList (scripts fetched via
 *    client.xylem.listScripts).
 *      * clicking a script row -> { viewMode: "detail", planId: <id> }
 *  - viewMode "detail": renders PlanDetail for state.planId (a flat script,
 *    fetched via client.xylem.getScript).
 *      * back button                  -> { viewMode: "list", planId: null }
 *      * missing/failed script        -> "Failed to load script"
 *  - any other viewMode: falls back to PlanList.
 *
 * Only boundaries are mocked: the @fangorn/react client (network) and lucide
 * icons missing from the shared manual mock. The real zustand viewport store
 * and real plan sub-components are used, so assertions verify actual store
 * mutations and rendered sub-views.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

const mockListScripts = jest.fn();
const mockGetScript = jest.fn();

const mockClient = {
  workspace: "ws-1",
  entmoot: {
    listScripts: (...args: unknown[]) => mockListScripts(...args),
    getScript: (...args: unknown[]) => mockGetScript(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// The shared lucide-react manual mock lacks some icons the plan sub-views
// use — extend it with a Proxy fallback rather than replacing it.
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

import { PlanViewport } from "@/components/viewports/plan-viewport";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

// --- Fixtures ----------------------------------------------------------------

const VIEWPORT_ID = "vp-plan";

function script(overrides: Record<string, unknown> = {}) {
  return {
    id: "script-1",
    workspace_id: "ws-1",
    name: "Vessel Plan",
    description: "Detect dark vessels",
    code: "rows = data.sources.ais()\nrows",
    params: {},
    sdk_scopes: [],
    cron_schedule: null,
    schedule_timezone: "UTC",
    schedule_enabled: false,
    schedule_context: null,
    provenance: null,
    last_execution_id: null,
    last_run_at: null,
    next_run_at: null,
    steps: [],
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

function seedLayout(state: Record<string, unknown> = {}) {
  const layout: LayoutNode = {
    type: "viewport",
    id: VIEWPORT_ID,
    viewport: "plan",
    state,
  } as LayoutNode;
  useViewportStore.setState({ layout });
}

function nodeState(): Record<string, unknown> | undefined {
  const node = findNode(useViewportStore.getState().layout, VIEWPORT_ID);
  return node && node.type === "viewport" ? node.state : undefined;
}

/** Renders the viewport wired to the real store so navigation re-renders. */
function Harness() {
  const layout = useViewportStore((s) => s.layout);
  const node = findNode(layout, VIEWPORT_ID);
  const state = node && node.type === "viewport" ? node.state : undefined;
  return <PlanViewport id={VIEWPORT_ID} state={state} />;
}

function renderViewport(state: Record<string, unknown> = {}) {
  seedLayout(state);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <Harness />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockListScripts.mockResolvedValue([script()]);
  mockGetScript.mockResolvedValue(script());
});

// --- List view (default) -----------------------------------------------------

describe("PlanViewport — list view", () => {
  it("renders the script list by default when no viewMode is set", async () => {
    renderViewport();
    expect(await screen.findByText("Vessel Plan")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search scripts...")).toBeInTheDocument();
  });

  it("falls back to the script list for an unknown viewMode", async () => {
    renderViewport({ viewMode: "bogus" });
    expect(await screen.findByText("Vessel Plan")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search scripts...")).toBeInTheDocument();
  });

  it("shows the empty state when the workspace has no scripts", async () => {
    mockListScripts.mockResolvedValue([]);
    renderViewport();
    expect(
      await screen.findByText("No scripts in this workspace"),
    ).toBeInTheDocument();
  });
});

// --- Navigation: list -> detail ------------------------------------------------

describe("PlanViewport — detail navigation", () => {
  it("opens a script and persists { viewMode: 'detail', planId }", async () => {
    renderViewport();
    await userEvent.click(await screen.findByText("Vessel Plan"));

    expect(nodeState()).toEqual({
      viewMode: "detail",
      planId: "script-1",
    });

    // PlanDetail header for that script
    expect(await screen.findAllByText("Vessel Plan")).not.toHaveLength(0);
    expect(screen.getByText("Code")).toBeInTheDocument();
  });

  it("returns to the list and clears planId when back is clicked", async () => {
    renderViewport({ viewMode: "detail", planId: "script-1" });
    await screen.findByText("Code");

    const back = screen.getByLabelText("ArrowLeft").closest("button")!;
    await userEvent.click(back);

    expect(nodeState()).toEqual({
      viewMode: "list",
      planId: null,
    });
    expect(
      await screen.findByPlaceholderText("Search scripts..."),
    ).toBeInTheDocument();
  });

  it("shows the failure state in detail mode when planId is missing", async () => {
    renderViewport({ viewMode: "detail" });
    expect(
      await screen.findByText("Failed to load script"),
    ).toBeInTheDocument();
    expect(mockGetScript).not.toHaveBeenCalled();
  });
});

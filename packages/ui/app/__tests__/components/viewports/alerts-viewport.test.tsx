/**
 * AlertsViewport contract (components/viewports/alerts-viewport.tsx)
 *
 * A viewport-registry component (props: { id, state }) that routes between two
 * alert sub-views based on `state.viewMode` and persists navigation by writing
 * partial state to the viewport store via setViewportState(id, ...):
 *
 *  - viewMode absent / "list" (default): renders AlertList, the monitoring wall
 *    (monitors fetched via client.xylem.listAlerts).
 *      * clicking a monitor card -> { viewMode: "detail", alertId: <id> }
 *  - viewMode "detail": renders AlertDetail for state.alertId (fetched via
 *    client.xylem.getAlert).
 *      * back button             -> { viewMode: "list", alertId: null }
 *      * missing/unknown alert -> "No alert here"; failed load -> a distinct message
 *  - There is NO "create" mode — monitors are declared by scripts, never
 *    created from the UI.
 *  - any other viewMode: falls back to AlertList.
 *
 * Only boundaries are mocked: the @fangorn/react client (network) and lucide
 * icons missing from the shared manual mock. The real zustand viewport store
 * and real alert sub-components are used, so assertions verify actual store
 * mutations and rendered sub-views.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

const mockListAlerts = jest.fn();
const mockGetAlert = jest.fn();
const mockGetScript = jest.fn();
const mockGetWorkspaceObject = jest.fn();
const mockDeleteAlert = jest.fn();

const mockClient = {
  workspace: "ws-1",
  xylem: {
    getWorkspaceObject: (...args: unknown[]) => mockGetWorkspaceObject(...args),
  },
  entmoot: {
    listAlerts: (...args: unknown[]) => mockListAlerts(...args),
    getAlert: (...args: unknown[]) => mockGetAlert(...args),
    getScript: (...args: unknown[]) => mockGetScript(...args),
    deleteAlert: (...args: unknown[]) => mockDeleteAlert(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// The shared lucide-react manual mock lacks some icons used by the alert
// sub-views — extend it with a Proxy fallback rather than replacing it.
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

import { AlertsViewport } from "@/components/viewports/alerts-viewport";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

// --- Fixtures ----------------------------------------------------------------

const VIEWPORT_ID = "vp-alerts";

const SUMMARY = {
  id: "al-1",
  workspace_id: "ws-1",
  name: "AIS Gap Alert",
  description: "Fires when vessels go dark",
  script_id: "script-1",
  state: "alarm" as const,
  reason: "5 vessels went dark",
  state_changed_at: null,
  last_run_at: null,
};

const DETAIL = {
  ...SUMMARY,
  details: { gap_count: 5 },
  source_dataset_ids: [],
  last_execution_id: null,
  created_at: null,
  updated_at: null,
};

function primeClient(alerts: unknown[] = [SUMMARY], detail: unknown = DETAIL) {
  mockListAlerts.mockResolvedValue(alerts);
  mockGetAlert.mockImplementation(async (id: string) =>
    id === DETAIL.id ? detail : Promise.reject(new Error("not found")),
  );
  mockGetScript.mockResolvedValue(null);
  mockGetWorkspaceObject.mockResolvedValue(null);
}

function seedLayout(state: Record<string, unknown> = {}) {
  const layout: LayoutNode = {
    type: "viewport",
    id: VIEWPORT_ID,
    viewport: "alerts",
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
  return <AlertsViewport id={VIEWPORT_ID} state={state} />;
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
  primeClient();
});

// --- List view (default) -----------------------------------------------------

describe("AlertsViewport — list view", () => {
  it("renders the monitoring wall by default when no viewMode is set", async () => {
    renderViewport();
    expect(await screen.findByText("AIS Gap Alert")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search alerts...")).toBeInTheDocument();
    // The alarming monitor is shown with its Alarm state label.
    expect(screen.getByText("Alarm")).toBeInTheDocument();
  });

  it("falls back to the monitoring wall for an unknown viewMode", async () => {
    renderViewport({ viewMode: "bogus" });
    expect(await screen.findByText("AIS Gap Alert")).toBeInTheDocument();
  });

  it("shows the empty state when there are no monitors", async () => {
    primeClient([]);
    renderViewport();
    expect(await screen.findByText(/No alerts yet\./)).toBeInTheDocument();
  });
});

// --- Navigation: list -> detail -> list --------------------------------------

describe("AlertsViewport — detail navigation", () => {
  it("opens a monitor and persists { viewMode: 'detail', alertId }", async () => {
    renderViewport();
    await userEvent.click(await screen.findByText("AIS Gap Alert"));

    expect(nodeState()).toEqual({ viewMode: "detail", alertId: "al-1" });

    // AlertDetail content for that monitor.
    expect(await screen.findByText("5 vessels went dark")).toBeInTheDocument();
    expect(screen.getByText("Fires when vessels go dark")).toBeInTheDocument();
  });

  it("returns to the list and clears alertId when back is clicked", async () => {
    renderViewport({ viewMode: "detail", alertId: "al-1" });
    await screen.findByText("5 vessels went dark");

    const back = screen.getByLabelText("ArrowLeft").closest("button")!;
    await userEvent.click(back);

    expect(nodeState()).toEqual({ viewMode: "list", alertId: null });
    expect(await screen.findByText("AIS Gap Alert")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search alerts...")).toBeInTheDocument();
  });

  it("reports a failed alert fetch as a load failure, with a way back", async () => {
    // The client mock rejects with a plain Error (no status), which is a transport
    // failure rather than a 404 — so this must NOT claim the alert was deleted.
    renderViewport({ viewMode: "detail", alertId: "al-missing" });
    expect(await screen.findByText("Couldn't load alert")).toBeInTheDocument();
    expect(screen.queryByText(/no longer exists/i)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /back/i })).toBeInTheDocument();
  });

  it("falls back to the list when alertId is missing in detail mode", async () => {
    // No activeAlertId → the viewport routes to the list, not the detail pane.
    renderViewport({ viewMode: "detail" });
    expect(await screen.findByText("AIS Gap Alert")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Search alerts...")).toBeInTheDocument();
  });
});

// --- No create mode ----------------------------------------------------------

describe("AlertsViewport — no create mode", () => {
  it("has no 'New Alert' affordance (monitors are declared by scripts)", async () => {
    renderViewport();
    await screen.findByText("AIS Gap Alert");
    expect(screen.queryByText("New Alert")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /New Alert/ }),
    ).not.toBeInTheDocument();
  });

  it("renders the monitoring wall (not a create form) for a stale create state", async () => {
    // A persisted "create" viewMode from an older build must degrade to the
    // list, since detail requires an alertId and there is no create branch.
    renderViewport({ viewMode: "create" });
    expect(await screen.findByText("AIS Gap Alert")).toBeInTheDocument();
    await userEvent.click(screen.getByText("AIS Gap Alert"));
    await waitFor(() =>
      expect(nodeState()).toEqual({ viewMode: "detail", alertId: "al-1" }),
    );
  });
});

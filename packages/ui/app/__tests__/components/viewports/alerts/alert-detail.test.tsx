/**
 * Contract under test: components/viewports/alerts/alert-detail.tsx
 *
 * <AlertDetail activeAlertId closeAlert /> is a pure "why is this alarming?"
 * renderer over useAlertDetail(activeAlertId). Everything it shows — state,
 * reason, evidence, source datasets, the declaring script — is server-provided;
 * it never re-computes state.
 *
 *  - Loading  -> "Loading alert..." placeholder.
 *  - No data -> "No alert here"; error -> a load-failure message. Both keep a
 *    back button. A 404 is authoritative and replaces an already-rendered
 *    alert; any other error leaves it standing.
 *  - Header: alert name, a back button (invokes closeAlert), a state badge
 *    ("Alarm" / "OK" / "Unknown"), and a Delete action that calls the delete
 *    mutation and, on success, closeAlert.
 *  - Body: the reason line; an Evidence section built from `details`; a
 *    Source datasets section (one row per source_dataset_ids entry); and a
 *    "Declared by" button that opens the declaring script via handleUIAction.
 *  - A source dataset row opens that dataset's detail in Explorer, whether
 *    Explorer is already open or the click creates it (the new pane mounts
 *    after the focus is set, so the detail must already be in its state).
 *
 * The alert data hooks (useAlertDetail / useDeleteAlert) are mocked directly.
 * usePlanDetail / useWorkspaceObject reach the network via the @fangorn/react
 * client, which is mocked at the boundary. The real zustand stores back
 * handleUIAction so navigation assertions verify actual store mutations.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mock: the alert data hooks ------------------------------------

const mockUseAlertDetail = jest.fn();
const mockDeleteMutate = jest.fn();

jest.mock("@/components/viewports/alerts/use-alerts", () => ({
  useAlertDetail: (id: string | null) => mockUseAlertDetail(id),
  useDeleteAlert: () => ({ mutate: mockDeleteMutate }),
}));

// --- Boundary mock: the Fangorn SDK client (network) ------------------------
// usePlanDetail (script name) and useWorkspaceObject (dataset title) both read
// through this client.

const mockGetScript = jest.fn();
const mockGetWorkspaceObject = jest.fn();

jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    workspace: "ws-1",
    xylem: {
      getWorkspaceObject: (...args: unknown[]) => mockGetWorkspaceObject(...args),
    },
    entmoot: {
      getScript: (...args: unknown[]) => mockGetScript(...args),
    },
  }),
}));

// The shared lucide-react manual mock does not export every icon this component
// (and DetailHeader) uses. Extend it with a Proxy fallback.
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

import { AlertDetail } from "@/components/viewports/alerts/alert-detail";
import { findViewportByType, useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useFocusSync } from "@/hooks/use-focus-sync";

const ALERT_ID = "alert-1";

function findExplorer() {
  return findViewportByType(useViewportStore.getState().layout, "explorer");
}

/**
 * Stands in for the Explorer pane: rendered only while the layout holds an
 * Explorer, and syncing focus into it exactly as DataTableViewport does.
 */
function ExplorerSync({ id, objectId }: { id: string; objectId: string | null }) {
  useFocusSync(id, objectId);
  return null;
}

function ExplorerProbe() {
  const explorer = useViewportStore((s) => findViewportByType(s.layout, "explorer"));
  if (!explorer || explorer.type !== "viewport") return null;
  const objectId = (explorer.state?.objectId as string | undefined) ?? null;
  return <ExplorerSync id={explorer.id} objectId={objectId} />;
}

// Full Alert-shaped fixture (GET /alerts/{id}).
function makeAlert(overrides: Record<string, unknown> = {}) {
  return {
    id: ALERT_ID,
    workspace_id: "ws-1",
    name: "High vessel count",
    description: "Fires when vessel count spikes",
    script_id: "script-42",
    state: "alarm",
    reason: "vessel count = 42",
    details: {},
    source_dataset_ids: [],
    state_changed_at: null,
    last_execution_id: null,
    last_run_at: null,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

interface SetupOpts {
  alert?: ReturnType<typeof makeAlert> | null;
  activeAlertId?: string | null;
  isLoading?: boolean;
  error?: Error | null;
}

function setup({
  alert = makeAlert(),
  activeAlertId = ALERT_ID,
  isLoading = false,
  error = null,
}: SetupOpts = {}) {
  mockUseAlertDetail.mockReturnValue({ data: alert, isLoading, error });

  const closeAlert = jest.fn();
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const utils = render(
    <QueryClientProvider client={queryClient}>
      <AlertDetail activeAlertId={activeAlertId} closeAlert={closeAlert} />
    </QueryClientProvider>,
  );
  return { ...utils, closeAlert, queryClient };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockGetScript.mockResolvedValue(null);
  mockGetWorkspaceObject.mockResolvedValue(null);
  // Real zustand store backs handleUIAction — reset it between tests.
  useSelectionStore.getState().reset();
  useViewportStore.setState({
    layout: { type: "viewport", id: "v-root", viewport: "alerts" } as never,
    activeViewportId: null,
  });
});

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

describe("AlertDetail — lifecycle", () => {
  it("shows the loading placeholder while the alert is being fetched", () => {
    setup({ alert: null, isLoading: true });
    expect(screen.getByText("Loading alert...")).toBeInTheDocument();
  });

  it("shows a missing-alert state when there is no data", () => {
    setup({ alert: null });
    expect(screen.getByText("No alert here")).toBeInTheDocument();
    expect(screen.getByText(/no longer exists/i)).toBeInTheDocument();
  });

  it("distinguishes a failed load from a missing alert", () => {
    // These used to render the same string, so a broken request looked like a
    // deleted alert.
    setup({ alert: null, error: new Error("boom") });
    expect(screen.getByText(/could not be loaded/i)).toBeInTheDocument();
    expect(screen.queryByText(/no longer exists/i)).not.toBeInTheDocument();
  });

  it("reads a 404 as deleted, not as a transient failure", () => {
    // The real deleted-alert path: the API 404s, so the error is an ApiError with
    // status 404. Reporting that as "try again" would loop the user forever.
    const { ApiError } = jest.requireActual("@fangorn/core");
    setup({ alert: null, error: new ApiError("not found", 404) });
    expect(screen.getByText("No alert here")).toBeInTheDocument();
    expect(screen.getByText(/no longer exists/i)).toBeInTheDocument();
  });

  it("keeps the rendered alert when a later poll fails transiently", () => {
    // The pane polls every 15s. Replacing a rendered alert with "no longer
    // exists" because one request flapped told an on-call reader the alert was
    // deleted; a non-404 proves nothing about the row and the next poll repairs
    // it, so what is already on screen stands.
    const { ApiError } = jest.requireActual("@fangorn/core");
    setup({
      alert: makeAlert({ state: "alarm", reason: "3 vessels went dark" }),
      error: new ApiError("upstream blew up", 500),
    });
    expect(screen.getByText("High vessel count")).toBeInTheDocument();
    expect(screen.getByText("3 vessels went dark")).toBeInTheDocument();
    expect(screen.queryByText(/no longer exists/i)).not.toBeInTheDocument();
  });

  it("replaces a rendered alert with the not-found state once it 404s", () => {
    // A 404 IS authoritative — the row is gone. Preferring the cached copy left
    // an open pane reading ALARM · "3 vessels went dark" indefinitely for a
    // deleted alert, re-checking every 5 minutes, with Delete still armed and
    // nothing on screen saying it was stale.
    const { ApiError } = jest.requireActual("@fangorn/core");
    setup({
      alert: makeAlert({ state: "alarm", reason: "3 vessels went dark" }),
      error: new ApiError("gone", 404),
    });
    expect(screen.getByText("No alert here")).toBeInTheDocument();
    expect(screen.getByText(/no longer exists/i)).toBeInTheDocument();
    // The stale evidence is off screen...
    expect(screen.queryByText("3 vessels went dark")).not.toBeInTheDocument();
    expect(screen.queryByText("Alarm")).not.toBeInTheDocument();
    // ...along with the actions that would act on a row that no longer exists.
    expect(
      screen.queryByRole("button", { name: /Delete/ }),
    ).not.toBeInTheDocument();
  });

  it("always offers a way back, so a stale alertId cannot strand the user", () => {
    // The previous not-found branch rendered no header at all.
    setup({ alert: null });
    expect(screen.getByRole("button", { name: /back/i })).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Header
// ---------------------------------------------------------------------------

describe("AlertDetail — header", () => {
  it("renders the name, description, reason and state badge", () => {
    setup({ alert: makeAlert({ state: "alarm", reason: "3 vessels went dark" }) });
    expect(screen.getByText("High vessel count")).toBeInTheDocument();
    expect(
      screen.getByText("Fires when vessel count spikes"),
    ).toBeInTheDocument();
    expect(screen.getByText("3 vessels went dark")).toBeInTheDocument();
    // The state badge label comes straight from alert.state.
    expect(screen.getByText("Alarm")).toBeInTheDocument();
  });

  it("shows the OK badge for an ok monitor", () => {
    setup({ alert: makeAlert({ state: "ok" }) });
    expect(screen.getByText("OK")).toBeInTheDocument();
  });

  it("invokes closeAlert from the header back button", async () => {
    const { closeAlert } = setup();
    const back = screen.getByLabelText("ArrowLeft").closest("button")!;
    await userEvent.click(back);
    expect(closeAlert).toHaveBeenCalledTimes(1);
  });
});

// ---------------------------------------------------------------------------
// Evidence, sources, declaring script
// ---------------------------------------------------------------------------

describe("AlertDetail — evidence, sources, declaring script", () => {
  it("renders evidence rows built from details", () => {
    setup({
      alert: makeAlert({
        details: { count: 42, top_vessel: "MV Zephyr" },
      }),
    });
    expect(screen.getByText("Evidence")).toBeInTheDocument();
    expect(screen.getByText("count")).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(screen.getByText("top_vessel")).toBeInTheDocument();
    expect(screen.getByText("MV Zephyr")).toBeInTheDocument();
  });

  it("omits the Evidence section when there are no details", () => {
    setup({ alert: makeAlert({ details: {} }) });
    expect(screen.queryByText("Evidence")).not.toBeInTheDocument();
  });

  it("expands an evidence row on click to reveal the full value", async () => {
    const user = userEvent.setup();
    // A long scalar that the collapsed row truncates — clicking must reveal it
    // in full (the row is a button; aria-expanded flips true).
    const longValue =
      "MV Aurora last seen 35.1N 139.7E at 08:14:02 UTC, 6.2h ago, heading 041";
    setup({ alert: makeAlert({ details: { detail: longValue } }) });

    const row = screen.getByRole("button", { name: /detail/ });
    expect(row).toHaveAttribute("aria-expanded", "false");

    await user.click(row);
    expect(row).toHaveAttribute("aria-expanded", "true");
    // The full value is present (collapsed truncation is CSS, but expanded adds
    // the pretty-printed block; either way the text is in the DOM once expanded).
    expect(screen.getAllByText(longValue).length).toBeGreaterThan(0);
  });

  it("pretty-prints a complex (object) evidence value when expanded", async () => {
    const user = userEvent.setup();
    setup({
      alert: makeAlert({ details: { window: { lo: 1, hi: 9 } } }),
    });
    const row = screen.getByRole("button", { name: /window/ });
    await user.click(row);
    // Expanded uses JSON.stringify(value, null, 2) — the keys appear on their
    // own indented lines, so the pretty-printed form contains "lo": 1.
    expect(screen.getByText(/"lo": 1/)).toBeInTheDocument();
  });

  it("renders source dataset rows with resolved titles or raw ids", async () => {
    mockGetWorkspaceObject.mockImplementation(async (id: string) =>
      id === "ds-a" ? { title: "Dataset A" } : null,
    );
    setup({ alert: makeAlert({ source_dataset_ids: ["ds-a", "ds-b"] }) });

    expect(screen.getByText("Source datasets")).toBeInTheDocument();
    expect(await screen.findByText("Dataset A")).toBeInTheDocument();
    expect(screen.getByText("ds-b")).toBeInTheDocument();
  });

  it("opens the source dataset's detail in an Explorer the click creates", async () => {
    mockGetWorkspaceObject.mockImplementation(async (id: string) =>
      id === "ds-a" ? { title: "Dataset A" } : null,
    );
    const { queryClient } = setup({
      alert: makeAlert({ source_dataset_ids: ["ds-a", "ds-b"] }),
    });
    // No Explorer anywhere in the layout before the click.
    expect(findExplorer()).toBeNull();

    await userEvent.click(await screen.findByRole("button", { name: /Dataset A/ }));

    // The Explorer pane mounts only now, after the click set focus.
    render(
      <QueryClientProvider client={queryClient}>
        <ExplorerProbe />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      const explorer = findExplorer();
      expect(explorer?.type === "viewport" && explorer.state).toMatchObject({
        viewMode: "detail",
        objectId: "ds-a",
        tab: "rows",
      });
    });
  });

  it("opens the source dataset's detail in an Explorer that is already open", async () => {
    useViewportStore.setState({
      layout: {
        type: "split",
        id: "root",
        direction: "horizontal",
        ratio: 0.5,
        children: [
          { type: "viewport", id: "v-root", viewport: "alerts" },
          { type: "viewport", id: "v-explorer", viewport: "explorer", state: { viewMode: "list" } },
        ],
      } as never,
    });
    render(<ExplorerProbe />);
    setup({ alert: makeAlert({ source_dataset_ids: ["ds-b"] }) });

    await userEvent.click(await screen.findByRole("button", { name: /ds-b/ }));

    await waitFor(() => {
      const explorer = findExplorer();
      expect(explorer?.id).toBe("v-explorer");
      expect(explorer?.type === "viewport" && explorer.state).toEqual({
        viewMode: "detail",
        objectId: "ds-b",
        tab: "rows",
      });
    });
  });

  it("shows the declaring script by its resolved name and opens it on click", async () => {
    mockGetScript.mockResolvedValue({ id: "script-42", name: "Vessel Watch" });
    setup({ alert: makeAlert({ script_id: "script-42" }) });

    expect(screen.getByText("Declared by")).toBeInTheDocument();
    const scriptButton = await screen.findByRole("button", {
      name: /Vessel Watch/,
    });
    await userEvent.click(scriptButton);

    // Real handleUIAction path: a plan viewport now exists holding the id.
    await waitFor(() => {
      const layout = JSON.stringify(useViewportStore.getState().layout);
      expect(layout).toContain('"viewport":"plan"');
      expect(layout).toContain('"planId":"script-42"');
    });
  });

  it("falls back to the raw script id when the script is unresolved", async () => {
    mockGetScript.mockResolvedValue(null);
    setup({ alert: makeAlert({ script_id: "script-42" }) });
    expect(
      screen.getByRole("button", { name: /script-42/ }),
    ).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Delete
// ---------------------------------------------------------------------------

describe("AlertDetail — delete", () => {
  it("requires a two-step confirm — the first Delete click does not delete", async () => {
    // Deleting a monitor removes its card and every user's ack of it, so the
    // first click must only ARM the confirm, never fire the mutation.
    mockDeleteMutate.mockImplementation(() => {});
    setup({ alert: makeAlert({ id: "alert-9" }) });

    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));

    expect(mockDeleteMutate).not.toHaveBeenCalled();
    // The confirm affordance is now shown.
    expect(screen.getByText("Delete alert?")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Confirm/ }),
    ).toBeInTheDocument();
  });

  it("deletes the monitor and closes the pane after confirming", async () => {
    // The component passes { onSuccess: closeAlert } to the mutation; drive it.
    mockDeleteMutate.mockImplementation((_id, opts) => opts?.onSuccess?.());
    const { closeAlert } = setup({ alert: makeAlert({ id: "alert-9" }) });

    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));

    expect(mockDeleteMutate).toHaveBeenCalledWith(
      "alert-9",
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    );
    expect(closeAlert).toHaveBeenCalledTimes(1);
  });

  it("Cancel dismisses the confirm without deleting", async () => {
    mockDeleteMutate.mockImplementation(() => {});
    const { closeAlert } = setup();

    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    await userEvent.click(screen.getByRole("button", { name: /Cancel/ }));

    expect(mockDeleteMutate).not.toHaveBeenCalled();
    expect(closeAlert).not.toHaveBeenCalled();
    // Back to the single Delete affordance.
    expect(screen.queryByText("Delete alert?")).not.toBeInTheDocument();
  });

  it("does not close the pane when the delete does not succeed", async () => {
    // Mutation invoked but onSuccess never fires (e.g. the delete failed).
    mockDeleteMutate.mockImplementation(() => {});
    const { closeAlert } = setup();
    await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
    await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));
    expect(mockDeleteMutate).toHaveBeenCalled();
    expect(closeAlert).not.toHaveBeenCalled();
  });
});

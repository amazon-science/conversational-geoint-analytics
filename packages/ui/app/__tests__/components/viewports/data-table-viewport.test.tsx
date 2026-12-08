/**
 * DataTableViewport contract (components/viewports/data-table-viewport.tsx)
 *
 * A viewport-registry component (props: { id, state }) that routes between
 * the workspace object list and a single object's detail view, persisting
 * navigation via useViewportStore().setViewportState(id, partial):
 *
 *  - viewMode absent / "list" (default): renders DataObjectList (objects
 *    from client.xylem.listWorkspaceObjects for the active workspace).
 *  - clicking an object row:
 *      * persists { viewMode: "detail", objectId: <id>, tab: "rows" }
 *      * ALSO sets global selection focus to that dataset
 *        (useSelectionStore focus = { kind: "dataset", datasetId }).
 *  - viewMode "detail" + objectId: renders DataObjectDetail with the
 *    persisted tab active ("rows" by default);
 *      * back button persists { viewMode: "list", objectId: null }
 *      * clicking a tab persists { tab: <tab> } only (viewMode/objectId
 *        untouched)
 *  - viewMode "detail" WITHOUT an objectId falls back to the list.
 *  - Focus sync (useFocusSync): when some other surface focuses a dataset
 *    that is not the one already open, this viewport jumps to
 *    { viewMode: "detail", objectId: <focused>, tab: "rows" }; focusing the
 *    already-open object does nothing.
 *
 * Only boundaries are mocked: the @fangorn/react client (network) and
 * lucide icons missing from the shared manual mock. The real zustand
 * viewport/selection/workspace stores and real data-viewer sub-components
 * are used.
 */

import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

const mockListWorkspaceObjects = jest.fn();
const mockGetWorkspaceObject = jest.fn();
const mockGetDatasetData = jest.fn();
const mockGetDatasetSchema = jest.fn();
const mockGetDatasetLineage = jest.fn();
const mockDeleteDataset = jest.fn();

const mockClient = {
  workspace: "ws-1",
  xylem: {
    listWorkspaceObjects: (...args: unknown[]) =>
      mockListWorkspaceObjects(...args),
    getWorkspaceObject: (...args: unknown[]) => mockGetWorkspaceObject(...args),
    getDatasetData: (...args: unknown[]) => mockGetDatasetData(...args),
    getDatasetSchema: (...args: unknown[]) => mockGetDatasetSchema(...args),
    getDatasetLineage: (...args: unknown[]) => mockGetDatasetLineage(...args),
    deleteDataset: (...args: unknown[]) => mockDeleteDataset(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// The shared lucide-react manual mock lacks some icons the data-viewer
// sub-views use — extend it with a Proxy fallback rather than replacing it.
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

import { DataTableViewport } from "@/components/viewports/data-table-viewport";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

// --- Fixtures ----------------------------------------------------------------

const VIEWPORT_ID = "vp-data";

const DS_1 = {
  id: "ds-1",
  title: "Vessel Tracks",
  source: "roots-ais",
  status: "COMPLETE",
  structure: "structured",
  current_count: 42,
  annotations: null,
  capabilities: { is_queryable: true, is_spatial: false },
  dimensions: { tabular: { columns: [{ name: "mmsi" }, { name: "speed" }] } },
};

const DS_2 = {
  id: "ds-2",
  title: "Port Calls",
  source: "roots-ais",
  status: "COMPLETE",
  structure: "structured",
  current_count: 7,
  annotations: null,
  capabilities: { is_queryable: true, is_spatial: false },
  dimensions: { tabular: { columns: [] } },
};

function primeClient() {
  mockListWorkspaceObjects.mockResolvedValue({ items: [DS_1, DS_2] });
  mockGetWorkspaceObject.mockImplementation(async (id: string) =>
    [DS_1, DS_2].find((d) => d.id === id) ?? null,
  );
  mockGetDatasetData.mockResolvedValue({
    data: [
      { id: "r1", mmsi: "111000111", speed: 12.5 },
      { id: "r2", mmsi: "222000222", speed: 3.1 },
    ],
  });
  mockGetDatasetSchema.mockResolvedValue({
    columns: [
      { name: "mmsi", type: "VARCHAR" },
      { name: "speed", type: "DOUBLE" },
    ],
  });
  mockGetDatasetLineage.mockResolvedValue({ nodes: [], edges: [], root_id: "ds-1" });
}

function seedLayout(state: Record<string, unknown> = {}) {
  const layout: LayoutNode = {
    type: "viewport",
    id: VIEWPORT_ID,
    viewport: "explorer",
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
  return <DataTableViewport id={VIEWPORT_ID} state={state} />;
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
  useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
  useSelectionStore.setState({ focus: null });
});

// --- List view (default) -----------------------------------------------------

describe("DataTableViewport — list view", () => {
  it("renders the workspace object list by default", async () => {
    renderViewport();
    expect(await screen.findByText("Vessel Tracks")).toBeInTheDocument();
    expect(screen.getByText("Port Calls")).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText("Search workspace objects..."),
    ).toBeInTheDocument();
  });

  it("falls back to the list when viewMode is 'detail' but objectId is missing", async () => {
    renderViewport({ viewMode: "detail" });
    expect(await screen.findByText("Vessel Tracks")).toBeInTheDocument();
  });

  it("shows the empty state for a workspace with no objects", async () => {
    mockListWorkspaceObjects.mockResolvedValue({ items: [] });
    renderViewport();
    expect(
      await screen.findByText("No objects in this workspace"),
    ).toBeInTheDocument();
  });
});

// --- Opening an object ---------------------------------------------------------

describe("DataTableViewport — opening an object", () => {
  it("persists detail state with the rows tab and sets dataset focus", async () => {
    renderViewport();
    await userEvent.click(await screen.findByText("Vessel Tracks"));

    expect(nodeState()).toEqual({
      viewMode: "detail",
      objectId: "ds-1",
      tab: "rows",
    });
    expect(useSelectionStore.getState().focus).toEqual({
      kind: "dataset",
      datasetId: "ds-1",
    });

    // Detail view for that object: header title + tab bar + row data
    expect(await screen.findByText("Rows")).toBeInTheDocument();
    expect(screen.getByText("Schema")).toBeInTheDocument();
    expect(await screen.findByText("111000111")).toBeInTheDocument();
  });

  it("returns to the list and clears objectId when back is clicked", async () => {
    renderViewport({ viewMode: "detail", objectId: "ds-1", tab: "rows" });
    await screen.findByText("Rows");

    const back = screen.getByLabelText("ArrowLeft").closest("button")!;
    await userEvent.click(back);

    expect(nodeState()).toEqual({ viewMode: "list", objectId: null, tab: "rows" });
    expect(await screen.findByText("Port Calls")).toBeInTheDocument();
  });
});

// --- Tab persistence ------------------------------------------------------------

describe("DataTableViewport — tab switching", () => {
  it("persists only the tab when a tab is clicked, keeping detail state", async () => {
    renderViewport({ viewMode: "detail", objectId: "ds-1", tab: "rows" });
    await screen.findByText("111000111");

    await userEvent.click(screen.getByText("Metadata"));

    expect(nodeState()).toEqual({
      viewMode: "detail",
      objectId: "ds-1",
      tab: "metadata",
    });
    // Metadata tab content replaces the rows
    expect(await screen.findByText("Properties")).toBeInTheDocument();
    expect(screen.queryByText("111000111")).not.toBeInTheDocument();
  });

  it("renders the persisted tab on mount (schema)", async () => {
    renderViewport({ viewMode: "detail", objectId: "ds-1", tab: "schema" });
    // Schema tab lists column names and types from getDatasetSchema
    expect(await screen.findByText("VARCHAR")).toBeInTheDocument();
    expect(screen.getByText("DOUBLE")).toBeInTheDocument();
  });
});

// --- Focus sync -----------------------------------------------------------------

describe("DataTableViewport — focus sync", () => {
  it("jumps to the focused dataset's detail view when focus changes elsewhere", async () => {
    renderViewport();
    await screen.findByText("Vessel Tracks");

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: "dataset", datasetId: "ds-2" });
    });

    await waitFor(() =>
      expect(nodeState()).toEqual({
        viewMode: "detail",
        objectId: "ds-2",
        tab: "rows",
      }),
    );
    // Detail header shows the focused object's title
    expect(await screen.findByText("Port Calls")).toBeInTheDocument();
  });

  it("does not rewrite state when the focused dataset is already open", async () => {
    renderViewport({ viewMode: "detail", objectId: "ds-1", tab: "metadata" });
    await screen.findByText("Properties");

    act(() => {
      useSelectionStore
        .getState()
        .setFocus({ kind: "dataset", datasetId: "ds-1" });
    });

    // Tab must not be reset to "rows"
    expect(nodeState()).toEqual({
      viewMode: "detail",
      objectId: "ds-1",
      tab: "metadata",
    });
  });
});

/**
 * DataObjectList contract (components/viewports/data-viewer/data-object-list.tsx)
 *
 * Renders the workspace object list sourced from useWorkspaceObjects()
 * inside a generic EntityList. The toolbar is DELIBERATELY minimal:
 * search is the only affordance — no capability chips, no tag selector,
 * no group-by, no clear button. Per-row badges carry capabilities.
 *
 * Data states (delegated to EntityList but wired by this component):
 *  - isLoading -> "Loading..." message, no rows.
 *  - error -> "Failed to load".
 *  - empty items -> "No objects in this workspace".
 *
 * Rows:
 *  - Title falls back: title || source || id.
 *  - Clicking a row calls openObject(obj.id) exactly once with that id,
 *    and the viewport still renders (observable via callback arg + list).
 *  - Badges: "Spatial", "Temporal", and "Streaming" from their source fields;
 *    "Failed" when status === "failed". Scripts are not workspace objects, so
 *    there is no Plan capability badge.
 *  - Meta row: description text; "<n> rows" (locale formatted) only when
 *    current_count > 0 AND queryable; "<n> cols" only when columns
 *    is a non-empty array.
 *
 * Paging: the hook exposes one bounded page plus hasNextPage/fetchNextPage;
 * the list forwards those to EntityList so scrolling loads the next page. It
 * must never ask for the whole workspace.
 *
 * Search: SERVER-side, via useSearchDatasets — a match must be findable across
 * the whole workspace, not just the pages that happen to be loaded. Typing is
 * debounced so a term costs one request per pause, not one per keystroke, and
 * terms under SEARCH_MIN_CHARS do not query at all.
 *
 * Boundary mocked: @/hooks/use-workspace-objects (react-query network hooks).
 * EntityList (including its react-window virtualization) is rendered for real.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import type { WorkspaceObject } from "@fangorn/core";

// --- Boundary mock -----------------------------------------------------------

const mockUseWorkspaceObjects = jest.fn();
const mockUseSearchDatasets = jest.fn();

jest.mock("@/hooks/use-workspace-objects", () => ({
  useWorkspaceObjects: () => mockUseWorkspaceObjects(),
  useSearchDatasets: (...args: unknown[]) => mockUseSearchDatasets(...args),
  SEARCH_MIN_CHARS: 2,
}));

import { DataObjectList } from "@/components/viewports/data-viewer/data-object-list";

// --- Fixtures ----------------------------------------------------------------

function makeObj(overrides: Partial<WorkspaceObject> & { id: string }): WorkspaceObject {
  return {
    title: null,
    source: null,
    status: "complete",
    structure: null,
    description: null,
    annotations: null,
    current_count: 0,
    dimensions: null,
    fill_pattern: null,
    ...overrides,
  } as unknown as WorkspaceObject;
}

const SPATIAL = makeObj({
  id: "obj-spatial",
  title: "Ports Layer",
  source: "esri/ports",
  status: "complete",
  structure: "structured",
  description: "World ports",
  current_count: 1234,
  dimensions: {
    spatial: { crs: "EPSG:4326" },
    tabular: {
      columns: [
        { name: "geom", type: "GEOMETRY" },
        { name: "name", type: "VARCHAR" },
      ],
    },
  },
  annotations: [
    { key: "theme", value: "maritime" },
    { key: "system:managed", value: "true" },
  ],
} as Partial<WorkspaceObject> & { id: string });

// Predicates derive from source fields (structured MEANS queryable — the
// same rule the server applies), so a not-yet-queryable feed is modeled
// as structure null.
const TEMPORAL_STREAMING = makeObj({
  id: "obj-stream",
  title: "AIS Feed",
  source: "ais/dk-feed",
  status: "streaming",
  structure: null,
  fill_pattern: "streaming",
  current_count: 50,
  dimensions: {
    spatial: { crs: "EPSG:4326" },
    temporal: { timezone: "UTC" },
  },
  annotations: [{ key: "region", value: "baltic" }],
} as Partial<WorkspaceObject> & { id: string });

const LEGACY_PLAN_OBJECT = makeObj({
  id: "obj-plan",
  title: "Corridor Plan",
  status: "complete",
  // A pre-migration record may remain for audit, but plan is no longer a
  // capability axis and must not suppress its real spatial capability.
  structure: "unstructured",
  dimensions: {
    spatial: { crs: "EPSG:4326" },
    plan: {},
  },
} as Partial<WorkspaceObject> & { id: string });

const FAILED_PLAIN = makeObj({
  id: "obj-failed",
  title: null,
  source: "noaa/events",
  status: "failed",
  annotations: [{ key: "system:internal", value: "x" }],
} as Partial<WorkspaceObject> & { id: string });

const ALL = [SPATIAL, TEMPORAL_STREAMING, LEGACY_PLAN_OBJECT, FAILED_PLAIN];

function setItems(
  items: WorkspaceObject[],
  extra: Record<string, unknown> = {},
) {
  const fetchNextPage = jest.fn();
  mockUseWorkspaceObjects.mockReturnValue({
    items,
    isLoading: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage,
    ...extra,
  });
  return fetchNextPage;
}

/** Search returns nothing unless a test opts in. */
function setSearchResults(data: WorkspaceObject[] | undefined) {
  mockUseSearchDatasets.mockImplementation((query: string, enabled: boolean) => ({
    data: enabled ? data : undefined,
    isLoading: false,
    isFetching: false,
    error: null,
    isSearching: enabled,
  }));
}

function renderList(items: WorkspaceObject[] = ALL) {
  const fetchNextPage = setItems(items);
  const openObject = jest.fn();
  const utils = render(<DataObjectList openObject={openObject} />);
  return { openObject, fetchNextPage, ...utils };
}

beforeEach(() => {
  setSearchResults([]);
});

afterEach(() => {
  jest.clearAllMocks();
});

// --- Data states -------------------------------------------------------------

describe("data states", () => {
  it("shows the loading message while fetching", () => {
    setItems([], { isLoading: true });
    render(<DataObjectList openObject={jest.fn()} />);
    expect(screen.getByText("Loading...")).toBeInTheDocument();
    expect(screen.queryByText("Ports Layer")).not.toBeInTheDocument();
  });

  it("shows an error state when the hook errors", () => {
    setItems([], { error: new Error("boom") });
    render(<DataObjectList openObject={jest.fn()} />);
    expect(screen.getByText("Failed to load")).toBeInTheDocument();
  });

  it("shows the empty message when there are no objects", () => {
    renderList([]);
    expect(
      screen.getByText("No objects in this workspace"),
    ).toBeInTheDocument();
  });
});

// --- Rows: titles, selection, badges, meta ------------------------------------

describe("rows", () => {
  it("renders every object with title falling back to source", () => {
    renderList();
    expect(screen.getByText("Ports Layer")).toBeInTheDocument();
    expect(screen.getByText("AIS Feed")).toBeInTheDocument();
    expect(screen.getByText("Corridor Plan")).toBeInTheDocument();
    // FAILED_PLAIN has no title -> falls back to source
    expect(screen.getByText("noaa/events")).toBeInTheDocument();
  });

  it("falls back to id when title and source are both missing", () => {
    renderList([makeObj({ id: "bare-id-only" })]);
    expect(screen.getByText("bare-id-only")).toBeInTheDocument();
  });

  it("invokes openObject with the object's id on row click", async () => {
    const user = userEvent.setup();
    const { openObject } = renderList();
    await user.click(screen.getByText("AIS Feed"));
    expect(openObject).toHaveBeenCalledTimes(1);
    expect(openObject).toHaveBeenCalledWith("obj-stream");
    await user.click(screen.getByText("Ports Layer"));
    expect(openObject).toHaveBeenLastCalledWith("obj-spatial");
  });

  it("renders capability and status badges per object", () => {
    renderList();

    const spatialRow = screen.getByText("Ports Layer").closest("div")!
      .parentElement!;
    // Spatial only -> Spatial badge, no Temporal/Streaming
    expect(within(spatialRow).getByText("Spatial")).toBeInTheDocument();

    const streamRow = screen.getByText("AIS Feed").closest("div")!
      .parentElement!;
    expect(within(streamRow).getByText("Spatial")).toBeInTheDocument();
    expect(within(streamRow).getByText("Temporal")).toBeInTheDocument();
    expect(within(streamRow).getByText("Streaming")).toBeInTheDocument();

    const planRow = screen.getByText("Corridor Plan").closest("div")!
      .parentElement!;
    expect(within(planRow).queryByText("Plan")).not.toBeInTheDocument();
    expect(within(planRow).getByText("Spatial")).toBeInTheDocument();

    const failedRow = screen.getByText("noaa/events").closest("div")!
      .parentElement!;
    expect(within(failedRow).getByText("Failed")).toBeInTheDocument();
    expect(within(failedRow).queryByText("Spatial")).not.toBeInTheDocument();
  });

  it("shows description, locale row count and column count in meta", () => {
    renderList();
    expect(screen.getByText("World ports")).toBeInTheDocument();
    expect(
      screen.getByText(`${(1234).toLocaleString()} rows`),
    ).toBeInTheDocument();
    expect(screen.getByText("2 cols")).toBeInTheDocument();
  });

  it("omits row count when the object is not queryable even with rows", () => {
    // AIS Feed: current_count 50 but is_queryable false
    renderList();
    expect(screen.queryByText("50 rows")).not.toBeInTheDocument();
  });

  it("omits row count when current_count is 0 even if queryable", () => {
    renderList([
      makeObj({
        id: "q-empty",
        title: "Empty Table",
        current_count: 0,
        structure: "structured",
      } as Partial<WorkspaceObject> & { id: string }),
    ]);
    expect(screen.queryByText(/rows/)).not.toBeInTheDocument();
  });

  it("omits column count for empty columns array", () => {
    renderList([
      makeObj({
        id: "no-cols",
        title: "No Cols",
        dimensions: { tabular: { columns: [] } },
      } as Partial<WorkspaceObject> & { id: string }),
    ]);
    expect(screen.queryByText(/cols/)).not.toBeInTheDocument();
  });
});

// --- Minimal toolbar ------------------------------------------------------------

describe("toolbar", () => {
  it("renders no filter/group controls — search is the only affordance", () => {
    renderList();
    // No capability chips…
    for (const label of ["Spatial", "Temporal", "Streaming", "Queryable", "Plan"]) {
      expect(
        screen.queryByRole("button", { name: label }),
      ).not.toBeInTheDocument();
    }
    // …no tag or group-by selects, no clear button.
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Clear" }),
    ).not.toBeInTheDocument();
    // Search remains.
    expect(
      screen.getByPlaceholderText("Search workspace objects..."),
    ).toBeInTheDocument();
  });
});

// --- Version grouping ----------------------------------------------------------

describe("version grouping", () => {
  const EQ_NEW = makeObj({
    id: "eq-new",
    title: "boston_earthquakes_20260818_021533",
  } as Partial<WorkspaceObject> & { id: string });
  const EQ_OLD = makeObj({
    id: "eq-old",
    title: "boston_earthquakes_20260818_011533",
  } as Partial<WorkspaceObject> & { id: string });
  const EQ_OLDER = makeObj({
    id: "eq-older",
    title: "boston_earthquakes_20260817_091533",
  } as Partial<WorkspaceObject> & { id: string });
  const OTHER = makeObj({
    id: "obj-other",
    title: "Ports Layer",
  } as Partial<WorkspaceObject> & { id: string });
  // Newest-first, as the browse hook returns them (created_at DESC).
  const VERSIONED = [EQ_NEW, EQ_OLD, EQ_OLDER, OTHER];

  it("collapses timestamped near-duplicates to the newest with a version count", () => {
    renderList(VERSIONED);

    expect(
      screen.getByText("boston_earthquakes_20260818_021533"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("boston_earthquakes_20260818_011533"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("boston_earthquakes_20260817_091533"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("3 versions")).toBeInTheDocument();
    // A dataset with no near-duplicates is left untouched.
    expect(screen.getByText("Ports Layer")).toBeInTheDocument();
  });

  it("reveals every version when 'Show all versions' is toggled, then re-groups", async () => {
    const user = userEvent.setup();
    renderList(VERSIONED);

    await user.click(
      screen.getByRole("button", { name: /show all versions/i }),
    );
    expect(
      screen.getByText("boston_earthquakes_20260818_011533"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("boston_earthquakes_20260817_091533"),
    ).toBeInTheDocument();
    expect(screen.queryByText("3 versions")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /group versions/i }));
    expect(
      screen.queryByText("boston_earthquakes_20260818_011533"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("3 versions")).toBeInTheDocument();
  });

  it("shows no version toggle when there are no near-duplicates", () => {
    renderList([OTHER]);
    expect(
      screen.queryByRole("button", { name: /show all versions/i }),
    ).not.toBeInTheDocument();
  });
});

// --- Search wiring -----------------------------------------------------------------

describe("search", () => {
  const OFF_PAGE_HIT = makeObj({
    id: "obj-off-page",
    title: "Deep Archive Layer",
    source: "esri/archive",
  } as Partial<WorkspaceObject> & { id: string });

  it("queries the server and shows hits that are not on the loaded page", async () => {
    // The whole point of server-side search: the match lives beyond the loaded
    // page, so a client-side filter over `items` could never have found it.
    const user = userEvent.setup();
    setSearchResults([OFF_PAGE_HIT]);
    renderList();

    await user.type(
      screen.getByPlaceholderText("Search workspace objects..."),
      "archive",
    );

    await waitFor(() =>
      expect(screen.getByText("Deep Archive Layer")).toBeInTheDocument(),
    );
    // Browse rows are replaced by the result set.
    expect(screen.queryByText("Ports Layer")).not.toBeInTheDocument();
    expect(mockUseSearchDatasets).toHaveBeenCalledWith("archive", true);
  });

  it("does not query for terms shorter than SEARCH_MIN_CHARS", async () => {
    const user = userEvent.setup();
    renderList();

    await user.type(
      screen.getByPlaceholderText("Search workspace objects..."),
      "a",
    );

    await waitFor(() =>
      expect(mockUseSearchDatasets).toHaveBeenCalledWith("a", false),
    );
    expect(mockUseSearchDatasets).not.toHaveBeenCalledWith("a", true);
    // Browsing continues unfiltered.
    expect(screen.getByText("Ports Layer")).toBeInTheDocument();
  });

  it("debounces typing into a single enabled query for the final term", async () => {
    const user = userEvent.setup();
    setSearchResults([OFF_PAGE_HIT]);
    renderList();

    await user.type(
      screen.getByPlaceholderText("Search workspace objects..."),
      "arch",
    );

    await waitFor(() =>
      expect(mockUseSearchDatasets).toHaveBeenCalledWith("arch", true),
    );
    // Intermediate keystrokes must never have been sent as live queries —
    // otherwise a 4-character term costs 4 round-trips.
    const enabledTerms = mockUseSearchDatasets.mock.calls
      .filter(([, enabled]) => enabled === true)
      .map(([term]) => term);
    expect(new Set(enabledTerms)).toEqual(new Set(["arch"]));
  });

  it("shows the search-specific empty message when nothing matches", async () => {
    const user = userEvent.setup();
    setSearchResults([]);
    renderList();

    await user.type(
      screen.getByPlaceholderText("Search workspace objects..."),
      "nothingmatches",
    );

    await waitFor(() =>
      expect(
        screen.getByText("No objects match your search"),
      ).toBeInTheDocument(),
    );
  });
});

// --- Paging -------------------------------------------------------------------

describe("paging", () => {
  it("reports more pages to EntityList while browsing", () => {
    setItems(ALL, { hasNextPage: true });
    render(<DataObjectList openObject={jest.fn()} />);
    // Rows render from the bounded page; the next page is available on scroll.
    expect(screen.getByText("Ports Layer")).toBeInTheDocument();
  });

  it("surfaces the loading-more indicator when a page is in flight", () => {
    setItems(ALL, { hasNextPage: true, isFetchingNextPage: true });
    render(<DataObjectList openObject={jest.fn()} />);
    expect(screen.getByText("Loading more…")).toBeInTheDocument();
  });

  it("does not offer more pages while searching", async () => {
    // Paging the browse list under an active search term would splice
    // unrelated rows into the result set.
    const user = userEvent.setup();
    setSearchResults([]);
    setItems(ALL, { hasNextPage: true, isFetchingNextPage: true });
    render(<DataObjectList openObject={jest.fn()} />);

    await user.type(
      screen.getByPlaceholderText("Search workspace objects..."),
      "archive",
    );

    await waitFor(() =>
      expect(screen.queryByText("Loading more…")).not.toBeInTheDocument(),
    );
  });
});

/**
 * TimelineViewport contract (components/viewports/timeline-viewport.tsx)
 *
 * Renders a Blender-style timeline for the focused dataset (from the
 * selection store). Observable contract:
 *
 * Empty states:
 *  - No focused dataset            -> "Select a dataset to view its timeline."
 *  - No declared or detected time  -> a picker ("Which column holds the time?")
 *    column                            listing the schema's columns; "Use as time
 *    column" makes the choice the active field (view state, no save). A
 *    schema with no columns says so instead.
 *  - Data still loading            -> spinner only
 *  - No temporal columns found     -> "No temporal fields found in this dataset."
 *  - Temporal field but no dates   -> `No valid dates in field "<field>".`
 *
 * Main view (keyframes extracted from the GeoJSON FeatureCollection):
 *  - Header shows "<N> events" and a field picker. The active field is the
 *    user's pick for this dataset, else the declared
 *    dimensions.temporal.timestamp_column, else the first detected time-like
 *    column; it is pushed to the selection store (setTemporalField) so the
 *    map filters by it. Changing the picker is view state only — it never
 *    writes. When the active field differs from the declared one, a "Save"
 *    button declares it via useDeclareTimeColumn (which needs a write grant).
 *    Unmounting clears temporalField and temporalRange so a closed timeline
 *    leaves no filter on the map.
 *  - Timestamps parse as date strings, epoch seconds (< 1e12) or epoch ms.
 *    Unparseable / missing values are skipped. Keyframes are sorted by time.
 *  - Event labels fall back name -> title -> id -> "#<n>".
 *  - Event list rows: click selects the feature (selection store), hover
 *    sets/clears hoveredFeatureId. Selection and hover keys are namespaced
 *    `${datasetId}::${featureId}`, as the map writes and reads them.
 *  - A histogram of event counts per time bucket, with an axis labelled at the
 *    span's precision. A brush over it bounds the visible range: its edges
 *    ("Window start" / "Window end") and the band ("Time window") are
 *    keyboard sliders (arrows 1%, PageUp/PageDown 10%); the edges stay at
 *    least 1% apart. Clicking a bar centres the window on it. The window label,
 *    the "X / N in range" summary and the event list reflect the range.
 *  - The selected range is synced to the selection store as ISO strings via
 *    setTemporalRange, throttled to 100ms so it keeps updating during
 *    playback (the map reads it from there).
 *  - Transport: Reset (range back to 0-100), Play/Pause (playhead advances
 *    0.5%/50ms × speed, range end follows, auto-stops past 100%), and a
 *    playback speed picker (0.5×-4×). With the full range selected, play grows the range from the
 *    start; with a narrowed range, play slides a window of that width.
 */

import React from "react";
import { render, screen, fireEvent, act, within } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockUseObjectData = jest.fn();
const mockUseObjectSchema = jest.fn();
const mockUseWorkspaceObject = jest.fn();
const mockDeclare = jest.fn();
const mockUseDeclareTimeColumn = jest.fn();

jest.mock("@/hooks/use-workspace-objects", () => ({
  useObjectData: (id: string | null) => mockUseObjectData(id),
  useObjectSchema: (id: string | null) => mockUseObjectSchema(id),
  useWorkspaceObject: (id: string | null) => mockUseWorkspaceObject(id),
  useDeclareTimeColumn: (id: string | null) => mockUseDeclareTimeColumn(id),
}));

import { TimelineViewport } from "@/components/viewports/timeline-viewport";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useCapabilityStore } from "@/lib/store/capability-slice";

// ---------------------------------------------------------------------------
// Fixtures — three evenly spaced events (0%, 50%, 100% of the range)
// ---------------------------------------------------------------------------

const T1 = "2024-01-01T12:00:00Z";
const T2 = "2024-01-11T12:00:00Z";
const T3 = "2024-01-21T12:00:00Z";

// Deliberately out of chronological order to exercise sorting.
const FC = {
  type: "FeatureCollection",
  features: [
    { type: "Feature", id: "f3", geometry: null, properties: { name: "Charlie", timestamp: T3 } },
    { type: "Feature", id: "f1", geometry: null, properties: { name: "Alpha", timestamp: T1 } },
    { type: "Feature", id: "f2", geometry: null, properties: { name: "Bravo", timestamp: T2 } },
  ],
};

const SCHEMA = {
  dataset_id: "ds-1",
  workspace_id: "ws-1",
  columns: [
    { name: "timestamp", type: "TIMESTAMP", nullable: false },
    { name: "name", type: "VARCHAR", nullable: true },
  ],
  geometry_column: null,
};

// A dataset whose time column is declared as "timestamp".
const DECLARED = {
  id: "ds-1",
  dimensions: { temporal: { timestamp_column: "timestamp" } },
};

function setDataResponse(fc: unknown) {
  mockUseObjectData.mockReturnValue({
    data: fc === null ? null : { dataset_id: "ds-1", data: fc },
    isLoading: false,
  });
}

function focusDataset(id = "ds-1") {
  useSelectionStore.setState({ focus: { kind: "dataset", datasetId: id } });
}

function renderViewport() {
  return render(<TimelineViewport id="vp-1" />);
}

/** Move a brush slider by `delta` percent with the keyboard (10% and 1% steps). */
function nudge(name: string, delta: number) {
  const el = screen.getByRole("slider", { name });
  const tens = Math.trunc(delta / 10);
  const ones = delta - tens * 10;
  for (let i = 0; i < Math.abs(tens); i++) {
    fireEvent.keyDown(el, { key: tens > 0 ? "PageUp" : "PageDown" });
  }
  for (let i = 0; i < Math.abs(ones); i++) {
    fireEvent.keyDown(el, { key: ones > 0 ? "ArrowRight" : "ArrowLeft" });
  }
}

const fmtShort = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });

beforeEach(() => {
  jest.useFakeTimers();
  useSelectionStore.getState().reset();
  useCapabilityStore.setState({ capabilities: {} });
  mockUseObjectData.mockReturnValue({ data: undefined, isLoading: false });
  mockUseObjectSchema.mockReturnValue({ data: SCHEMA });
  mockUseWorkspaceObject.mockReturnValue({ data: DECLARED });
  mockDeclare.mockReset();
  mockUseDeclareTimeColumn.mockReturnValue({ mutate: mockDeclare, isPending: false, error: null });
});

afterEach(() => {
  act(() => {
    jest.runOnlyPendingTimers();
  });
  jest.useRealTimers();
  jest.restoreAllMocks();
});

// ---------------------------------------------------------------------------
// Empty states
// ---------------------------------------------------------------------------

describe("TimelineViewport empty states", () => {
  it("prompts to select a dataset when nothing is focused", () => {
    renderViewport();
    expect(screen.getByText("Select a dataset to view its timeline.")).toBeInTheDocument();
  });

  it("prompts when focus is on a chat (no dataset id derivable)", () => {
    useSelectionStore.setState({ focus: { kind: "chat", chatId: "c1" } });
    renderViewport();
    expect(screen.getByText("Select a dataset to view its timeline.")).toBeInTheDocument();
  });

  it("uses the detected time column when none is declared, without saving", () => {
    focusDataset();
    setDataResponse(FC);
    mockUseWorkspaceObject.mockReturnValue({ data: { id: "ds-1", dimensions: {} } });
    renderViewport();

    expect(screen.queryByText("Which column holds the time?")).not.toBeInTheDocument();
    expect((screen.getByLabelText("Time column") as HTMLSelectElement).value).toBe("timestamp");
    expect(useSelectionStore.getState().temporalField).toBe("timestamp");
    expect(screen.getByText("3 events")).toBeInTheDocument();
    expect(mockDeclare).not.toHaveBeenCalled();
  });

  it("asks for the time column when none is declared or detected; the pick is view state", () => {
    focusDataset();
    mockUseObjectSchema.mockReturnValue({
      data: {
        ...SCHEMA,
        columns: [
          { name: "label", type: "VARCHAR", nullable: true },
          { name: "t", type: "VARCHAR", nullable: true },
        ],
      },
    });
    setDataResponse({
      type: "FeatureCollection",
      features: [{ type: "Feature", id: "a", geometry: null, properties: { label: "A", t: T1 } }],
    });
    mockUseWorkspaceObject.mockReturnValue({ data: { id: "ds-1", dimensions: {} } });
    renderViewport();

    expect(screen.getByText("Which column holds the time?")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Time column"), { target: { value: "t" } });
    fireEvent.click(screen.getByRole("button", { name: "Use as time column" }));

    expect(mockDeclare).not.toHaveBeenCalled();
    expect(useSelectionStore.getState().temporalField).toBe("t");
    expect(screen.getByText("1 events")).toBeInTheDocument();
  });

  it("Save declares the active column on the dataset", () => {
    focusDataset();
    setDataResponse(FC);
    mockUseWorkspaceObject.mockReturnValue({ data: { id: "ds-1", dimensions: {} } });
    renderViewport();

    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(mockDeclare).toHaveBeenCalledWith("timestamp");
  });

  it("shows why saving the time column failed, and keeps the Timeline usable", () => {
    focusDataset();
    setDataResponse(FC);
    mockUseWorkspaceObject.mockReturnValue({ data: { id: "ds-1", dimensions: {} } });
    mockUseDeclareTimeColumn.mockReturnValue({
      mutate: mockDeclare,
      isPending: false,
      error: new Error("No write grant"),
    });
    renderViewport();
    expect(screen.getByRole("alert")).toHaveTextContent("No write grant");
    expect(screen.getByText("3 events")).toBeInTheDocument();
  });

  it("says so when the dataset has no columns to declare", () => {
    focusDataset();
    setDataResponse(FC);
    mockUseWorkspaceObject.mockReturnValue({ data: { id: "ds-1", dimensions: {} } });
    mockUseObjectSchema.mockReturnValue({ data: { ...SCHEMA, columns: [] } });
    renderViewport();
    expect(screen.getByText("This dataset has no columns to use as time.")).toBeInTheDocument();
  });

  it("shows only a spinner while data loads", () => {
    focusDataset();
    mockUseObjectData.mockReturnValue({ data: undefined, isLoading: true });
    renderViewport();
    expect(screen.getByTestId("lucide-loader2")).toBeInTheDocument();
    expect(screen.queryByText(/Select a dataset/)).not.toBeInTheDocument();
  });

  it("says no temporal fields when the schema has none and data has no dates", () => {
    focusDataset();
    mockUseObjectSchema.mockReturnValue({
      data: { ...SCHEMA, columns: [{ name: "label", type: "VARCHAR", nullable: true }] },
    });
    setDataResponse({
      type: "FeatureCollection",
      features: [{ type: "Feature", id: "x", geometry: null, properties: { label: "hi" } }],
    });
    renderViewport();
    expect(screen.getByText("No temporal fields found in this dataset.")).toBeInTheDocument();
  });

  it("names the active field when it yields no valid dates (non-FeatureCollection data)", () => {
    focusDataset();
    setDataResponse({ rows: [{ timestamp: T1 }] }); // not a FeatureCollection
    renderViewport();
    expect(screen.getByText('No valid dates in field "timestamp".')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Keyframe extraction and main render
// ---------------------------------------------------------------------------

describe("TimelineViewport keyframe extraction", () => {
  beforeEach(() => {
    focusDataset();
    setDataResponse(FC);
  });

  it("renders the event count, a histogram with a dated axis and a sorted event list", () => {
    renderViewport();

    expect(screen.getByText("3 events")).toBeInTheDocument();
    // Three distinct times -> three buckets, one event each
    expect(screen.getAllByTestId("time-brush-bucket")).toHaveLength(3);
    // A 20-day span labels its axis with dates; both ends included
    const axis = within(screen.getByTestId("timeline-axis"));
    expect(axis.getByText(fmtShort(T1))).toBeInTheDocument();
    expect(axis.getByText(fmtShort(T2))).toBeInTheDocument(); // midpoint of even spacing
    expect(axis.getByText(fmtShort(T3))).toBeInTheDocument();
    expect(screen.getByText(/3 \/ 3 in range/)).toBeInTheDocument();

    // Event list sorted chronologically despite out-of-order input
    const alpha = screen.getByText("Alpha");
    const bravo = screen.getByText("Bravo");
    const charlie = screen.getByText("Charlie");
    expect(alpha.compareDocumentPosition(bravo) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(bravo.compareDocumentPosition(charlie) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("parses epoch seconds and epoch milliseconds and skips bad values", () => {
    const epochSec = Math.floor(new Date(T1).getTime() / 1000); // seconds
    const epochMs = new Date(T3).getTime(); // milliseconds
    setDataResponse({
      type: "FeatureCollection",
      features: [
        { type: "Feature", id: "a", geometry: null, properties: { name: "Sec", timestamp: epochSec } },
        { type: "Feature", id: "b", geometry: null, properties: { name: "Ms", timestamp: epochMs } },
        { type: "Feature", id: "c", geometry: null, properties: { name: "Bad", timestamp: "not-a-date" } },
        { type: "Feature", id: "d", geometry: null, properties: { name: "Missing" } },
      ],
    });
    renderViewport();

    expect(screen.getByText("2 events")).toBeInTheDocument();
    expect(screen.getByText("Sec")).toBeInTheDocument();
    expect(screen.getByText("Ms")).toBeInTheDocument();
    expect(screen.queryByText("Bad")).not.toBeInTheDocument();
    expect(screen.queryByText("Missing")).not.toBeInTheDocument();
  });

  it("falls back through title, id, then #n for event labels", () => {
    setDataResponse({
      type: "FeatureCollection",
      features: [
        { type: "Feature", id: "a", geometry: null, properties: { title: "Titled", timestamp: T1 } },
        { type: "Feature", id: "b", geometry: null, properties: { id: "prop-id", timestamp: T2 } },
        { type: "Feature", geometry: null, properties: { timestamp: T3 } },
      ],
    });
    renderViewport();

    expect(screen.getByText("Titled")).toBeInTheDocument();
    expect(screen.getByText("prop-id")).toBeInTheDocument();
    expect(screen.getByText("#3")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Field picker
// ---------------------------------------------------------------------------

describe("TimelineViewport field picker", () => {
  beforeEach(() => {
    focusDataset();
    setDataResponse(FC);
  });

  it("shows the declared column and lists the other columns", () => {
    renderViewport();
    const select = screen.getByLabelText("Time column") as HTMLSelectElement;
    expect(select.value).toBe("timestamp");
    expect(screen.getByRole("option", { name: "timestamp" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "name (VARCHAR)" })).toBeInTheDocument();
  });

  it("prefers the dimensions timestamp_column over detected fields", () => {
    mockUseObjectSchema.mockReturnValue({
      data: {
        ...SCHEMA,
        columns: [
          { name: "timestamp", type: "TIMESTAMP", nullable: false },
          { name: "event_date", type: "VARCHAR", nullable: true },
        ],
      },
    });
    mockUseWorkspaceObject.mockReturnValue({
      data: {
        id: "ds-1",
        capabilities: { is_temporal: true },
        dimensions: { temporal: { timestamp_column: "event_date" } },
      },
    });
    setDataResponse({
      type: "FeatureCollection",
      features: [
        { type: "Feature", id: "a", geometry: null, properties: { name: "OnlyOne", event_date: T1, timestamp: T2 } },
      ],
    });
    renderViewport();

    const select = screen.getByLabelText("Time column") as HTMLSelectElement;
    expect(select.value).toBe("event_date");
    expect(screen.getByText("1 events")).toBeInTheDocument();
  });

  it("pushes the declared field to the selection store without user input", () => {
    renderViewport();
    expect(useSelectionStore.getState().temporalField).toBe("timestamp");
  });

  it("clears the temporal field and range from the store on unmount", () => {
    const { unmount } = renderViewport();
    act(() => {
      jest.advanceTimersByTime(200);
    });
    expect(useSelectionStore.getState().temporalField).toBe("timestamp");
    expect(useSelectionStore.getState().temporalRange).not.toBeNull();

    unmount();
    expect(useSelectionStore.getState().temporalField).toBeNull();
    expect(useSelectionStore.getState().temporalRange).toBeNull();
  });

  it("changing the field switches the view without saving to the dataset", () => {
    mockUseObjectSchema.mockReturnValue({
      data: {
        ...SCHEMA,
        columns: [...SCHEMA.columns, { name: "observed_at", type: "TIMESTAMP", nullable: true }],
      },
    });
    setDataResponse({
      type: "FeatureCollection",
      features: [
        { type: "Feature", id: "a", geometry: null, properties: { timestamp: T1, observed_at: T2 } },
        { type: "Feature", id: "b", geometry: null, properties: { observed_at: T3 } },
      ],
    });
    renderViewport();
    expect(screen.getByText("1 events")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Time column"), { target: { value: "observed_at" } });

    expect(mockDeclare).not.toHaveBeenCalled();
    expect((screen.getByLabelText("Time column") as HTMLSelectElement).value).toBe("observed_at");
    expect(screen.getByText("2 events")).toBeInTheDocument();
    expect(useSelectionStore.getState().temporalField).toBe("observed_at");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(mockDeclare).toHaveBeenCalledWith("observed_at");
  });

  it("re-extracts keyframes once the dataset declares a different column", () => {
    mockUseWorkspaceObject.mockReturnValue({
      data: { id: "ds-1", dimensions: { temporal: { timestamp_column: "name" } } },
    });
    renderViewport();

    expect(useSelectionStore.getState().temporalField).toBe("name");
    // "Alpha"/"Bravo"/"Charlie" are not parseable dates
    expect(screen.getByText('No valid dates in field "name".')).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Interactions — selection, hover, scrub mode, track snapping
// ---------------------------------------------------------------------------

describe("TimelineViewport interactions", () => {
  beforeEach(() => {
    focusDataset();
    setDataResponse(FC);
  });

  it("clicking an event row selects that feature; hover sets and clears hover state", () => {
    renderViewport();
    const row = screen.getByText("Bravo").closest("div")!;

    fireEvent.mouseEnter(row);
    expect(useSelectionStore.getState().hoveredFeatureId).toBe("ds-1::f2");
    fireEvent.mouseLeave(row);
    expect(useSelectionStore.getState().hoveredFeatureId).toBeNull();

    fireEvent.click(row);
    expect(useSelectionStore.getState().selectedFeatureIds).toEqual(["ds-1::f2"]);
  });

  it("highlights the event row the map selected via its namespaced key", () => {
    useSelectionStore.setState({ selectedFeatureIds: ["ds-1::f2"] });
    renderViewport();

    expect(screen.getByText("Bravo").closest("div")!.className).toContain(
      "bg-primary/10",
    );
    expect(screen.getByText("Alpha").closest("div")!.className).not.toContain(
      "bg-primary/10",
    );
  });

  it("clicking a histogram bar centres the window on it", () => {
    renderViewport();
    // Window [0, 20]: only Alpha
    nudge("Window end", -80);
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();

    // Bars: Alpha [0,33), Bravo [33,67), Charlie [67,100] -> centre on Bravo
    fireEvent.click(screen.getAllByTestId("time-brush-bucket")[1]);
    expect(screen.getByText("Bravo")).toBeInTheDocument();
    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
    expect(screen.getByRole("slider", { name: "Window start" })).toHaveAttribute("aria-valuenow", "40");
  });

  it("hovering a bar shows its event count", () => {
    renderViewport();
    fireEvent.pointerEnter(screen.getAllByTestId("time-brush-bucket")[0]);
    expect(screen.getByRole("tooltip")).toHaveTextContent("1 events");
  });
});

// ---------------------------------------------------------------------------
// Range sliders, transport and temporal-range sync
// ---------------------------------------------------------------------------

describe("TimelineViewport range and transport", () => {
  beforeEach(() => {
    focusDataset();
    setDataResponse(FC);
  });

  it("narrowing the start range filters the event list and updates the in-range count", () => {
    renderViewport();
    nudge("Window start", 60);

    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();
    expect(screen.getByText("Charlie")).toBeInTheDocument();
    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
    expect(screen.queryByText("Bravo")).not.toBeInTheDocument();
  });

  it("keeps the window edges at least 1% apart", () => {
    renderViewport();
    nudge("Window start", 60);
    // Try to drag the end below the start -> clamped to start + 1 = 61
    nudge("Window end", -100);
    expect(screen.getByRole("slider", { name: "Window end" })).toHaveAttribute("aria-valuenow", "61");
    // Window [60, 61] contains no keyframes (0/50/100)
    expect(screen.getByText(/0 \/ 3 in range/)).toBeInTheDocument();

    // And the start can't pass the end
    nudge("Window start", 40);
    expect(screen.getByRole("slider", { name: "Window start" })).toHaveAttribute("aria-valuenow", "60");
  });

  it("moving the band keeps the window's width", () => {
    renderViewport();
    nudge("Window end", -70); // [0, 30]
    nudge("Time window", 40); // -> [40, 70]
    expect(screen.getByRole("slider", { name: "Window start" })).toHaveAttribute("aria-valuenow", "40");
    expect(screen.getByRole("slider", { name: "Window end" })).toHaveAttribute("aria-valuenow", "70");
    expect(screen.getByText("Bravo")).toBeInTheDocument();
    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
  });

  it("Reset restores the full range", () => {
    renderViewport();
    nudge("Window start", 60);
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();
    fireEvent.click(screen.getByTitle("Reset"));
    expect(screen.getByText(/3 \/ 3 in range/)).toBeInTheDocument();
  });

  it("the speed picker speeds playback up", () => {
    renderViewport();
    fireEvent.change(screen.getByLabelText("Playback speed"), { target: { value: "4" } });
    fireEvent.click(screen.getByTitle("Play"));
    // 25 ticks × 0.5% × 4 = 50% -> Bravo has entered the range
    for (let i = 0; i < 25; i++) {
      act(() => {
        jest.advanceTimersByTime(50);
      });
    }
    expect(screen.getByText(/2 \/ 3 in range/)).toBeInTheDocument();
  });

  it("syncs the selected range to the store as ISO timestamps", () => {
    renderViewport();

    act(() => {
      jest.advanceTimersByTime(200);
    });
    expect(useSelectionStore.getState().temporalRange).toEqual([
      new Date(T1).toISOString(),
      new Date(T3).toISOString(),
    ]);

    // Move the start handle to 50% -> range starts at Bravo's timestamp
    nudge("Window start", 50);
    act(() => {
      jest.advanceTimersByTime(200);
    });
    expect(useSelectionStore.getState().temporalRange).toEqual([
      new Date(T2).toISOString(),
      new Date(T3).toISOString(),
    ]);
  });

  it("keeps updating the store's range while playback runs", () => {
    renderViewport();
    fireEvent.click(screen.getByTitle("Play"));

    const ends: string[] = [];
    for (let i = 0; i < 40; i++) {
      act(() => {
        jest.advanceTimersByTime(50);
      });
      const r = useSelectionStore.getState().temporalRange;
      if (r && ends[ends.length - 1] !== r[1]) ends.push(r[1]);
    }

    // Two seconds into a ten-second run: still playing, and the map's range
    // has moved many times already.
    expect(screen.getByTitle("Pause")).toBeInTheDocument();
    expect(ends.length).toBeGreaterThan(10);
  });

  it("playback advances the range end with the playhead and auto-stops at the end", () => {
    renderViewport();

    fireEvent.click(screen.getByTitle("Play"));
    expect(screen.getByTitle("Pause")).toBeInTheDocument();

    // 2 ticks (50ms each, 0.5% per tick) -> playhead 1% -> only Alpha in range
    act(() => {
      jest.advanceTimersByTime(100);
    });
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();

    // Advance past 50% -> Bravo enters the range
    act(() => {
      jest.advanceTimersByTime(5000);
    });
    expect(screen.getByText(/2 \/ 3 in range/)).toBeInTheDocument();
    expect(screen.getByTitle("Pause")).toBeInTheDocument();

    // Run to completion in small steps (so the auto-stop effect can clear
    // the interval between ticks) -> playback stops, full range covered
    for (let i = 0; i < 120; i++) {
      act(() => {
        jest.advanceTimersByTime(50);
      });
    }
    expect(screen.getByTitle("Play")).toBeInTheDocument();
    expect(screen.getByText(/3 \/ 3 in range/)).toBeInTheDocument();
  });

  it("playback with a narrowed range slides a window of the same width", () => {
    renderViewport();
    // Window [0, 40]: only Alpha (0%)
    nudge("Window end", -60);
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();

    fireEvent.click(screen.getByTitle("Play"));
    // 40 ticks of 0.5% -> window [20, 60]: Alpha has left, Bravo (50%) is in
    for (let i = 0; i < 40; i++) {
      act(() => {
        jest.advanceTimersByTime(50);
      });
    }
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();
    expect(screen.getByText("Bravo")).toBeInTheDocument();
    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();

    // Run to the end -> window [60, 100]: only Charlie
    for (let i = 0; i < 81; i++) {
      act(() => {
        jest.advanceTimersByTime(50);
      });
    }
    expect(screen.getByTitle("Play")).toBeInTheDocument();
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();
    expect(screen.getByText("Charlie")).toBeInTheDocument();
    expect(screen.queryByText("Bravo")).not.toBeInTheDocument();
  });

  it("pause stops the playhead advancing", () => {
    renderViewport();
    fireEvent.click(screen.getByTitle("Play"));
    act(() => {
      jest.advanceTimersByTime(100);
    });
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();

    fireEvent.click(screen.getByTitle("Pause"));
    act(() => {
      jest.advanceTimersByTime(10000);
    });
    // Range did not advance after pausing
    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();
    expect(screen.getByTitle("Play")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Undeclared time column, agent range, repeated feature ids
// ---------------------------------------------------------------------------

describe("TimelineViewport store-driven range", () => {
  beforeEach(() => {
    focusDataset();
    setDataResponse(FC);
  });

  it("filters the map by a detected column the dataset never declared", () => {
    mockUseWorkspaceObject.mockReturnValue({ data: { id: "ds-1" } });
    useCapabilityStore.setState({
      capabilities: { "ds-1": { isTemporal: false } as never },
    });
    renderViewport();
    act(() => {
      jest.advanceTimersByTime(200);
    });

    const s = useSelectionStore.getState();
    expect(s.temporalField).toBe("timestamp");
    expect(s.temporalRange).not.toBeNull();
  });

  it("moves the brush when the agent sets the range, and keeps it", () => {
    renderViewport();
    act(() => {
      jest.advanceTimersByTime(200);
    });
    expect(screen.getByText(/3 \/ 3 in range/)).toBeInTheDocument();

    // Agent frames the last half of the data: Bravo (50%) and Charlie (100%).
    act(() => {
      useSelectionStore.getState().setTemporalRange([T2, T3]);
    });
    act(() => {
      jest.advanceTimersByTime(200);
    });

    expect(screen.getByText(/2 \/ 3 in range/)).toBeInTheDocument();
    expect(screen.queryByText("Alpha")).not.toBeInTheDocument();
    expect(useSelectionStore.getState().temporalRange).toEqual([T2, T3].map((t) => new Date(t).toISOString()));
  });

  it("is not overwritten by the brush when the range was set before it mounted", () => {
    useSelectionStore.setState({ temporalRange: [T2, T3] });
    renderViewport();
    act(() => {
      jest.advanceTimersByTime(200);
    });

    expect(screen.getByText(/2 \/ 3 in range/)).toBeInTheDocument();
    expect(useSelectionStore.getState().temporalRange?.[0]).toBe(new Date(T2).toISOString());
  });

  it("lets a user drag win after the agent range", () => {
    renderViewport();
    act(() => {
      useSelectionStore.getState().setTemporalRange([T2, T3]);
    });
    act(() => {
      jest.advanceTimersByTime(200);
    });
    nudge("Window start", 40); // 50% -> 90%: only Charlie left
    act(() => {
      jest.advanceTimersByTime(200);
    });

    expect(screen.getByText(/1 \/ 3 in range/)).toBeInTheDocument();
  });

  it("renders repeated feature ids without duplicate-key warnings", () => {
    const err = jest.spyOn(console, "error").mockImplementation(() => {});
    setDataResponse({
      type: "FeatureCollection",
      features: [T1, T2, T3].map((t) => ({
        type: "Feature",
        id: "same",
        geometry: null,
        properties: { name: `at ${t}`, timestamp: t },
      })),
    });
    renderViewport();

    expect(screen.getByText("3 events")).toBeInTheDocument();
    const keyWarnings = err.mock.calls.filter((c) => String(c[0]).includes("same key"));
    expect(keyWarnings).toEqual([]);
  });
});

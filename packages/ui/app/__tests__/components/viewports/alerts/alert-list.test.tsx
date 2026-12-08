/**
 * Tests for components/viewports/alerts/alert-list.tsx
 *
 * CONTRACT (declared-state model):
 *
 * AlertList({ openAlert }) is a pure card-grid renderer over useAlertList().
 * The card colour and ordering come entirely from the server-declared
 * `state` column — the UI never derives whether a monitor is alarming.
 *
 * 1. Lifecycle: shows "Loading alerts..." while fetching and a
 *    "Couldn't load alerts: <message>" error state on query failure.
 *
 * 2. Cards: one card per monitor, showing name, reason, and a state label
 *    ("Alarm" / "OK" / "Unknown") driven by alert.state.
 *
 * 3. Alarming count: a "N alarming" chip counts monitors whose state is
 *    "alarm"; hidden when none are alarming.
 *
 * 4. Search: filters cards by name, reason, and description.
 *
 * 5. Click: clicking a card calls openAlert(alert.id).
 *
 * The useAlertList hook (the network boundary) is mocked directly, matching
 * the plan viewport tests' "mock the seam the component actually calls" style.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

// --- Boundary mock: the data hook the component calls ------------------------

const mockUseAlertList = jest.fn();

jest.mock("@/components/viewports/alerts/use-alerts", () => ({
  useAlertList: () => mockUseAlertList(),
}));

// The shared lucide-react manual mock lacks some icons the card grid uses —
// extend it with a Proxy fallback rather than replacing it.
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

import { AlertList } from "@/components/viewports/alerts/alert-list";

// --- Fixtures ----------------------------------------------------------------

// AlertSummary-shaped fixture (the card grid row).
function makeAlert(overrides: Record<string, unknown> & { id: string }) {
  return {
    workspace_id: "ws-1",
    name: "Dark ships",
    description: "vessels going dark near the strait",
    script_id: "script-1",
    state: "ok",
    reason: "",
    state_changed_at: null,
    last_run_at: null,
    ...overrides,
  };
}

function primeList(
  alerts: ReturnType<typeof makeAlert>[] = [],
  extra: Record<string, unknown> = {},
) {
  mockUseAlertList.mockReturnValue({
    data: alerts,
    isLoading: false,
    error: null,
    ...extra,
  });
}

function renderList() {
  const openAlert = jest.fn();
  const utils = render(<AlertList openAlert={openAlert} />);
  return { openAlert, ...utils };
}

beforeEach(() => {
  jest.clearAllMocks();
  primeList([]);
});

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

describe("AlertList lifecycle", () => {
  it("shows the loading message while monitors are being fetched", () => {
    primeList([], { data: undefined, isLoading: true });
    renderList();
    expect(screen.getByText("Loading alerts...")).toBeInTheDocument();
  });

  it("shows a failure message when the query errors", () => {
    primeList([], { data: undefined, error: new Error("gateway down") });
    renderList();
    expect(
      screen.getByText(/Couldn't load alerts: gateway down/),
    ).toBeInTheDocument();
  });

  it("shows the empty message when there are no monitors", () => {
    primeList([]);
    renderList();
    expect(screen.getByText(/No alerts yet\./)).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Cards + state colours
// ---------------------------------------------------------------------------

describe("AlertList cards", () => {
  it("renders one card per monitor with its name, reason, and state label", () => {
    primeList([
      makeAlert({
        id: "a-1",
        name: "Dark ships",
        state: "alarm",
        reason: "3 vessels went dark",
      }),
      makeAlert({ id: "a-2", name: "Loitering", state: "ok" }),
      makeAlert({ id: "a-3", name: "Unseen sensor", state: "unknown" }),
    ]);
    renderList();

    expect(screen.getByText("Dark ships")).toBeInTheDocument();
    expect(screen.getByText("3 vessels went dark")).toBeInTheDocument();
    expect(screen.getByText("Loitering")).toBeInTheDocument();
    expect(screen.getByText("Unseen sensor")).toBeInTheDocument();

    // State labels come straight from alert.state.
    expect(screen.getByText("Alarm")).toBeInTheDocument();
    expect(screen.getByText("OK")).toBeInTheDocument();
    expect(screen.getByText("Unknown")).toBeInTheDocument();
  });

  it("counts alarming monitors and hides the chip when none are alarming", () => {
    primeList([
      makeAlert({ id: "a-1", state: "alarm", name: "One" }),
      makeAlert({ id: "a-2", state: "alarm", name: "Two" }),
      makeAlert({ id: "a-3", state: "ok", name: "Three" }),
    ]);
    const { rerender } = render(<AlertList openAlert={jest.fn()} />);
    expect(screen.getByText("2 alarming")).toBeInTheDocument();

    primeList([makeAlert({ id: "a-3", state: "ok", name: "Three" })]);
    rerender(<AlertList openAlert={jest.fn()} />);
    expect(screen.queryByText(/alarming/)).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Search
// ---------------------------------------------------------------------------

describe("AlertList search", () => {
  it("filters cards by name, reason, and description text", async () => {
    primeList([
      makeAlert({
        id: "a-1",
        name: "Dark ships",
        description: "AIS gaps",
        reason: "3 vessels went dark",
      }),
      makeAlert({
        id: "a-2",
        name: "Loitering",
        description: "slow vessels offshore",
        reason: "vessel idling 6h",
      }),
    ]);
    renderList();
    const user = userEvent.setup();
    const search = screen.getByPlaceholderText("Search alerts...");

    // Matches on name.
    await user.type(search, "loiter");
    expect(screen.getByText("Loitering")).toBeInTheDocument();
    expect(screen.queryByText("Dark ships")).not.toBeInTheDocument();

    // Matches on description.
    await user.clear(search);
    await user.type(search, "AIS gaps");
    expect(screen.getByText("Dark ships")).toBeInTheDocument();
    expect(screen.queryByText("Loitering")).not.toBeInTheDocument();

    // Matches on reason.
    await user.clear(search);
    await user.type(search, "idling");
    expect(screen.getByText("Loitering")).toBeInTheDocument();
    expect(screen.queryByText("Dark ships")).not.toBeInTheDocument();
  });

  it("shows a no-match message when the search excludes every monitor", async () => {
    primeList([makeAlert({ id: "a-1", name: "Dark ships" })]);
    renderList();
    const user = userEvent.setup();
    await user.type(
      screen.getByPlaceholderText("Search alerts..."),
      "zzz-nothing",
    );
    expect(screen.getByText("No alerts match your search.")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Click
// ---------------------------------------------------------------------------

describe("AlertList actions", () => {
  it("opens a monitor when its card is clicked", async () => {
    primeList([makeAlert({ id: "a-1", name: "Dark ships" })]);
    const { openAlert } = renderList();
    const user = userEvent.setup();

    await user.click(screen.getByText("Dark ships"));
    expect(openAlert).toHaveBeenCalledWith("a-1");
  });
});

/**
 * CapabilityList contract (components/viewports/capabilities/capability-list.tsx)
 *
 * Renders the searchable list of deployed capabilities fetched via
 * useCapabilityList() (roots-mlops-capabilities ListCapabilities through the
 * fangorn gateway client).
 *
 * - While the list loads -> "Loading capabilities...".
 * - Empty list -> "No capabilities registered".
 * - A failed fetch -> "Failed to load", not the empty message.
 * - Each capability row shows:
 *   - its name,
 *   - a kind badge (tabular/tensor/text/bytes/compute label) whose variant
 *     follows KIND_VARIANTS (tabular -> default, tensor -> accent,
 *     text/bytes -> muted, unmapped kinds like compute -> default),
 *   - a health badge: "Healthy" when healthy === true, "Down" when
 *     healthy === false, "Unknown" when healthy === null (exactly one of
 *     the three),
 *   - its description,
 *   - when eval_metrics is set, at most the first three metrics formatted
 *     as "name: <value to 3 decimals>",
 *   - when updated_at is set, a relative "time ago" stamp (omitted when
 *     null).
 * - Typing in the search box filters rows by name, description and kind
 *   (case-insensitive); non-matching rows disappear and "No items match
 *   your search" shows when nothing matches.
 * - Clicking a row calls onSelect with the capability NAME (not id).
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- SDK client boundary mock (network) --------------------------------------

const mockInvokeTool = jest.fn();

const mockClient = {
  workspace: "ws-1",
  gateway: {
    invokeTool: (...args: unknown[]) => mockInvokeTool(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

import { CapabilityList } from "@/components/viewports/capabilities/capability-list";
import type { CapabilityItem } from "@/components/viewports/capabilities/use-capabilities";

// --- Fixtures ---------------------------------------------------------------

function makeCapability(overrides: Partial<CapabilityItem>): CapabilityItem {
  return {
    id: "cap-1",
    name: "vessel-classifier",
    endpoint_name: "vessel-classifier-endpoint",
    model_name: "vessel-model",
    model_ref: null,
    description: "Classifies vessels from AIS tracks.",
    instructions: "",
    input_schema: {},
    output_schema: {},
    dataset_ids: [],
    kind: "tabular",
    sample_input: null,
    eval_metrics: null,
    healthy: null,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

function stubCapabilities(items: CapabilityItem[]) {
  mockInvokeTool.mockResolvedValue({
    content: [{ type: "text", text: JSON.stringify(items) }],
  });
}

function renderList(onSelect: (name: string) => void = jest.fn()) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <CapabilityList onSelect={onSelect} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
});

// --- Tests --------------------------------------------------------------------

it("shows a loading message while capabilities load", () => {
  mockInvokeTool.mockReturnValue(new Promise(() => {}));
  renderList();
  expect(screen.getByText("Loading capabilities...")).toBeInTheDocument();
});

it("shows the empty message when no capabilities are registered", async () => {
  stubCapabilities([]);
  renderList();
  expect(
    await screen.findByText("No capabilities registered"),
  ).toBeInTheDocument();
});

it("shows the fetch error instead of the empty message during an outage", async () => {
  mockInvokeTool.mockRejectedValue(new Error("gateway down"));
  renderList();
  expect(await screen.findByText("Failed to load")).toBeInTheDocument();
  expect(
    screen.queryByText("No capabilities registered"),
  ).not.toBeInTheDocument();
});

it("renders name, kind badge, description, metrics and updated stamp per capability", async () => {
  const fiveMinutesAgo = new Date(Date.now() - 5 * 60_000).toISOString();
  stubCapabilities([
    makeCapability({
      id: "cap-1",
      name: "vessel-classifier",
      kind: "tabular",
      healthy: true,
      description: "Classifies vessels from AIS tracks.",
      eval_metrics: {
        accuracy: 0.91234,
        f1: 0.8,
        recall: 0.75,
        precision: 0.99, // 4th metric — must be dropped from the chip line
      },
      updated_at: fiveMinutesAgo,
    }),
    makeCapability({
      id: "cap-2",
      name: "trajectory-forecaster",
      kind: "tensor",
      healthy: false,
      description: "Predicts future positions.",
      eval_metrics: null,
      updated_at: null,
    }),
  ]);
  renderList();

  expect(await screen.findByText("vessel-classifier")).toBeInTheDocument();
  expect(screen.getByText("trajectory-forecaster")).toBeInTheDocument();

  // Kind badges.
  expect(screen.getByText("tabular")).toBeInTheDocument();
  expect(screen.getByText("tensor")).toBeInTheDocument();

  // Descriptions.
  expect(
    screen.getByText("Classifies vessels from AIS tracks."),
  ).toBeInTheDocument();
  expect(screen.getByText("Predicts future positions.")).toBeInTheDocument();

  // Metrics: first three only, three decimal places each.
  expect(
    screen.getByText("accuracy: 0.912 f1: 0.800 recall: 0.750"),
  ).toBeInTheDocument();
  expect(screen.queryByText(/precision/)).not.toBeInTheDocument();

  // Relative time only for the row with updated_at.
  expect(screen.getByText("5m ago")).toBeInTheDocument();
});

it("styles the kind badge per KIND_VARIANTS, defaulting for unmapped kinds", async () => {
  stubCapabilities([
    makeCapability({ id: "cap-1", name: "tab-cap", kind: "tabular" }),
    makeCapability({ id: "cap-2", name: "ten-cap", kind: "tensor" }),
    makeCapability({ id: "cap-3", name: "txt-cap", kind: "text" }),
    makeCapability({ id: "cap-4", name: "cmp-cap", kind: "compute" }),
  ]);
  renderList();
  await screen.findByText("tab-cap");

  // tabular -> "default" variant.
  expect(screen.getByText("tabular")).toHaveClass("text-content-tertiary");
  // tensor -> "accent" variant.
  expect(screen.getByText("tensor")).toHaveClass("text-primary-text");
  // text -> "muted" variant.
  expect(screen.getByText("text")).toHaveClass("text-indigo-400");
  // compute is not in KIND_VARIANTS -> falls back to "default".
  expect(screen.getByText("compute")).toHaveClass("text-content-tertiary");
});

it.each([
  [true, "Healthy", ["Down", "Unknown"]],
  [false, "Down", ["Healthy", "Unknown"]],
  [null, "Unknown", ["Healthy", "Down"]],
] as const)(
  "healthy === %s shows exactly the %s badge",
  async (healthy, expected, absent) => {
    stubCapabilities([makeCapability({ healthy })]);
    renderList();

    expect(await screen.findByText(expected)).toBeInTheDocument();
    for (const label of absent) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
  },
);

it("filters by name/description/kind and shows the no-match message", async () => {
  const user = userEvent.setup();
  stubCapabilities([
    makeCapability({
      id: "cap-1",
      name: "vessel-classifier",
      description: "Classifies vessels.",
      kind: "tabular",
    }),
    makeCapability({
      id: "cap-2",
      name: "port-forecaster",
      description: "Forecasts arrivals.",
      kind: "tensor",
    }),
  ]);
  renderList();
  await screen.findByText("vessel-classifier");

  const search = screen.getByPlaceholderText("Search capabilities...");

  // Match on kind (case-insensitive).
  await user.type(search, "TENSOR");
  expect(screen.getByText("port-forecaster")).toBeInTheDocument();
  expect(screen.queryByText("vessel-classifier")).not.toBeInTheDocument();

  // Match on description.
  await user.clear(search);
  await user.type(search, "classifies");
  expect(screen.getByText("vessel-classifier")).toBeInTheDocument();
  expect(screen.queryByText("port-forecaster")).not.toBeInTheDocument();

  // No match.
  await user.clear(search);
  await user.type(search, "zzz-nothing");
  expect(
    screen.getByText("No items match your search"),
  ).toBeInTheDocument();
});

it("clicking a row reports the capability name via onSelect", async () => {
  const user = userEvent.setup();
  const onSelect = jest.fn();
  stubCapabilities([
    makeCapability({ id: "cap-9", name: "vessel-classifier" }),
  ]);
  renderList(onSelect);

  await user.click(await screen.findByText("vessel-classifier"));

  expect(onSelect).toHaveBeenCalledTimes(1);
  expect(onSelect).toHaveBeenCalledWith("vessel-classifier");
});

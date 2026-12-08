/**
 * CapabilityDetail contract (components/viewports/capabilities/capability-detail.tsx)
 *
 * Renders the detail page for a single deployed capability, looked up
 * by name from useCapabilityList() (roots-mlops-capabilities ListCapabilities via
 * the fangorn gateway client).
 *
 * Not-found state (capabilityName is null, unknown, or list still loading):
 *  - "Capability not found" message plus a "Back to list" button that
 *    invokes onBack.
 *
 * Found state:
 *  - Header: back (ArrowLeft) button -> onBack; capability name; a
 *    "Playground" button -> onOpenPlayground.
 *  - Pipeline visualization with the five stages Discover / Code / Train /
 *    Deploy / Register. Each stage shows a check mark (✓) when complete,
 *    a cross (✗) when degraded, or a neutral dot when pending:
 *      healthy === true  -> all five complete (5 checks, 0 crosses)
 *      healthy === false -> Deploy stage degraded (4 checks, 1 cross)
 *      healthy === null  -> Deploy stage pending (4 checks, 0 crosses)
 *  - Status row: "Healthy" / "Endpoint Down" / "Unknown" matching the
 *    healthy flag, plus the endpoint name and — only when updated_at is
 *    set — an "Updated <relative time>" stamp.
 *  - Description paragraph only when description is non-empty.
 *  - "Metrics" section only when eval_metrics is non-null; numeric values
 *    render with 4 decimal places, non-numeric values render as-is.
 *  - "Input Schema" / "Output Schema" tables listing each property with its
 *    type (or "any" when untyped) and a "req" marker for required props.
 *    A schema with no properties renders no table at all.
 *  - "Training Datasets" chips only when dataset_ids is non-empty.
 *  - "Instructions" block only when instructions is non-empty.
 */

import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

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

// The shared lucide-react manual mock does not include ArrowLeft — extend it
// rather than replacing it.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactActual = jest.requireActual("react");
  const icon = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      ReactActual.createElement("svg", {
        "data-testid": `lucide-${name.toLowerCase()}`,
        ...props,
      });
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return {
    ...actual,
    ArrowLeft: actual.ArrowLeft ?? icon("ArrowLeft"),
  };
});

import { CapabilityDetail } from "@/components/viewports/capabilities/capability-detail";
import type { CapabilityItem } from "@/components/viewports/capabilities/use-capabilities";

// --- Fixtures ---------------------------------------------------------------

function makeCapability(overrides: Partial<CapabilityItem>): CapabilityItem {
  return {
    id: "cap-1",
    name: "vessel-classifier",
    endpoint_name: "vessel-classifier-endpoint",
    model_name: "vessel-model",
    model_ref: null,
    description: "Classifies vessel types from AIS tracks.",
    instructions: "Send AIS rows; returns a vessel class per row.",
    input_schema: {
      properties: {
        mmsi: { type: "string", description: "Vessel MMSI" },
        speed: { type: "number" },
        heading: {},
      },
      required: ["mmsi"],
    },
    output_schema: {
      properties: {
        vessel_class: { type: "string" },
      },
      required: [],
    },
    dataset_ids: ["ds-ais-2024", "ds-ais-2025"],
    kind: "tabular",
    sample_input: null,
    eval_metrics: { accuracy: 0.912345, grade: "A" as unknown as number },
    healthy: true,
    created_at: "2026-07-01T00:00:00Z",
    updated_at: null,
    ...overrides,
  };
}

function stubCapabilities(items: CapabilityItem[]) {
  mockInvokeTool.mockResolvedValue({
    content: [{ type: "text", text: JSON.stringify(items) }],
  });
}

function renderDetail(
  props: Partial<React.ComponentProps<typeof CapabilityDetail>> = {},
) {
  const onBack = jest.fn();
  const onOpenPlayground = jest.fn();
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const utils = render(
    <QueryClientProvider client={queryClient}>
      <CapabilityDetail
        capabilityName="vessel-classifier"
        onBack={onBack}
        onOpenPlayground={onOpenPlayground}
        {...props}
      />
    </QueryClientProvider>,
  );
  return { ...utils, onBack, onOpenPlayground };
}

/** Counts of complete (✓) and degraded (✗) stage indicators. */
function stageIndicatorCounts() {
  return {
    checks: screen.queryAllByText("✓").length,
    crosses: screen.queryAllByText("✗").length,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
});

// --- Not-found state ----------------------------------------------------------

describe("not-found state", () => {
  it("shows 'Capability not found' while the list is still loading", () => {
    mockInvokeTool.mockReturnValue(new Promise(() => {}));
    renderDetail();

    expect(screen.getByText("Capability not found")).toBeInTheDocument();
  });

  it("shows 'Capability not found' for an unknown name and Back to list fires onBack", async () => {
    const user = userEvent.setup();
    stubCapabilities([makeCapability({})]);
    const { onBack } = renderDetail({ capabilityName: "does-not-exist" });

    expect(await screen.findByText("Capability not found")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Back to list" }));
    expect(onBack).toHaveBeenCalledTimes(1);
    // The detail header never rendered.
    expect(screen.queryByText("Playground")).not.toBeInTheDocument();
  });
});

// --- Header -------------------------------------------------------------------

describe("header", () => {
  it("shows the capability name, back arrow -> onBack, Playground -> onOpenPlayground", async () => {
    const user = userEvent.setup();
    stubCapabilities([makeCapability({})]);
    const { onBack, onOpenPlayground } = renderDetail();

    expect(await screen.findByText("vessel-classifier")).toBeInTheDocument();
    expect(screen.queryByText("Capability not found")).not.toBeInTheDocument();

    const backButton = screen
      .getByTestId("lucide-arrowleft")
      .closest("button") as HTMLElement;
    await user.click(backButton);
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(onOpenPlayground).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: /playground/i }));
    expect(onOpenPlayground).toHaveBeenCalledTimes(1);
  });
});

// --- Pipeline + status by health -----------------------------------------------

describe("pipeline stages and status", () => {
  it("renders the five stage labels", async () => {
    stubCapabilities([makeCapability({})]);
    renderDetail();

    await screen.findByText("Discover");
    for (const stage of ["Discover", "Code", "Train", "Deploy", "Register"]) {
      expect(screen.getByText(stage)).toBeInTheDocument();
    }
  });

  it("healthy=true -> all five stages complete and status 'Healthy'", async () => {
    stubCapabilities([makeCapability({ healthy: true })]);
    renderDetail();

    expect(await screen.findByText("Healthy")).toBeInTheDocument();
    expect(stageIndicatorCounts()).toEqual({ checks: 5, crosses: 0 });
    expect(screen.queryByText("Endpoint Down")).not.toBeInTheDocument();
    expect(screen.queryByText("Unknown")).not.toBeInTheDocument();
  });

  it("healthy=false -> Deploy stage degraded and status 'Endpoint Down'", async () => {
    stubCapabilities([makeCapability({ healthy: false })]);
    renderDetail();

    expect(await screen.findByText("Endpoint Down")).toBeInTheDocument();
    expect(stageIndicatorCounts()).toEqual({ checks: 4, crosses: 1 });
    // The cross belongs to the Deploy stage box.
    const deployBox = screen.getByText("Deploy")
      .parentElement as HTMLElement;
    expect(within(deployBox).getByText("✗")).toBeInTheDocument();
    expect(screen.queryByText("Healthy")).not.toBeInTheDocument();
  });

  it("healthy=null -> Deploy stage pending (no cross) and status 'Unknown'", async () => {
    stubCapabilities([makeCapability({ healthy: null })]);
    renderDetail();

    expect(await screen.findByText("Unknown")).toBeInTheDocument();
    expect(stageIndicatorCounts()).toEqual({ checks: 4, crosses: 0 });
    const deployBox = screen.getByText("Deploy")
      .parentElement as HTMLElement;
    expect(within(deployBox).queryByText("✓")).not.toBeInTheDocument();
    expect(screen.queryByText("Healthy")).not.toBeInTheDocument();
    expect(screen.queryByText("Endpoint Down")).not.toBeInTheDocument();
  });
});

// --- Status row extras ----------------------------------------------------------

describe("status row", () => {
  it("shows the endpoint name", async () => {
    stubCapabilities([makeCapability({})]);
    renderDetail();

    expect(
      await screen.findByText("vessel-classifier-endpoint"),
    ).toBeInTheDocument();
  });

  it("shows a relative 'Updated ...' stamp only when updated_at is set", async () => {
    const fiveMinAgo = new Date(Date.now() - 5 * 60_000).toISOString();
    stubCapabilities([makeCapability({ updated_at: fiveMinAgo })]);
    renderDetail();

    expect(await screen.findByText("Updated 5m ago")).toBeInTheDocument();
  });

  it("omits the Updated stamp when updated_at is null", async () => {
    stubCapabilities([makeCapability({ updated_at: null })]);
    renderDetail();

    await screen.findByText("vessel-classifier-endpoint");
    expect(screen.queryByText(/^Updated /)).not.toBeInTheDocument();
  });
});

// --- Optional sections ------------------------------------------------------------

describe("optional sections", () => {
  it("renders description, metrics, datasets and instructions when present", async () => {
    stubCapabilities([makeCapability({})]);
    renderDetail();

    expect(
      await screen.findByText("Classifies vessel types from AIS tracks."),
    ).toBeInTheDocument();

    // Metrics: number formatted to 4 dp, non-number rendered verbatim.
    expect(screen.getByText("Metrics")).toBeInTheDocument();
    expect(screen.getByText("accuracy")).toBeInTheDocument();
    expect(screen.getByText("0.9123")).toBeInTheDocument();
    expect(screen.getByText("grade")).toBeInTheDocument();
    expect(screen.getByText("A")).toBeInTheDocument();

    // Training datasets chips.
    expect(screen.getByText("Training Datasets")).toBeInTheDocument();
    expect(screen.getByText("ds-ais-2024")).toBeInTheDocument();
    expect(screen.getByText("ds-ais-2025")).toBeInTheDocument();

    // Instructions block.
    expect(screen.getByText("Instructions")).toBeInTheDocument();
    expect(
      screen.getByText("Send AIS rows; returns a vessel class per row."),
    ).toBeInTheDocument();
  });

  it("omits description, metrics, datasets and instructions when absent", async () => {
    stubCapabilities([
      makeCapability({
        description: "",
        instructions: "",
        eval_metrics: null,
        dataset_ids: [],
      }),
    ]);
    renderDetail();

    await screen.findByText("vessel-classifier-endpoint");
    expect(
      screen.queryByText("Classifies vessel types from AIS tracks."),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Metrics")).not.toBeInTheDocument();
    expect(screen.queryByText("Training Datasets")).not.toBeInTheDocument();
    expect(screen.queryByText("Instructions")).not.toBeInTheDocument();
  });
});

// --- Schema tables ------------------------------------------------------------------

describe("schema tables", () => {
  it("lists each property with its type ('any' fallback) and a req marker for required props", async () => {
    stubCapabilities([makeCapability({})]);
    renderDetail();

    expect(await screen.findByText("Input Schema")).toBeInTheDocument();
    expect(screen.getByText("Output Schema")).toBeInTheDocument();

    // Input: mmsi is required (req), typed string.
    const mmsiRow = screen.getByText("mmsi").closest("div") as HTMLElement;
    expect(within(mmsiRow).getByText("string")).toBeInTheDocument();
    expect(within(mmsiRow).getByText("req")).toBeInTheDocument();

    // speed: typed but optional.
    const speedRow = screen.getByText("speed").closest("div") as HTMLElement;
    expect(within(speedRow).getByText("number")).toBeInTheDocument();
    expect(within(speedRow).queryByText("req")).not.toBeInTheDocument();

    // heading: untyped -> "any".
    const headingRow = screen
      .getByText("heading")
      .closest("div") as HTMLElement;
    expect(within(headingRow).getByText("any")).toBeInTheDocument();

    // Output schema property renders too, without req marker.
    const outRow = screen
      .getByText("vessel_class")
      .closest("div") as HTMLElement;
    expect(within(outRow).queryByText("req")).not.toBeInTheDocument();
  });

  it("renders no table when a schema has no properties", async () => {
    stubCapabilities([
      makeCapability({ input_schema: {}, output_schema: { properties: {} } }),
    ]);
    renderDetail();

    await screen.findByText("vessel-classifier-endpoint");
    expect(screen.queryByText("Input Schema")).not.toBeInTheDocument();
    expect(screen.queryByText("Output Schema")).not.toBeInTheDocument();
  });
});

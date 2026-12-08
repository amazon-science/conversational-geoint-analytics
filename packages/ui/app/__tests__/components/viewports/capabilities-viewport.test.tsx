/**
 * CapabilitiesViewport contract (components/viewports/capabilities-viewport.tsx)
 *
 * A viewport-registry component (props: { id, state }) that routes between
 * capability sub-views based on `state.viewMode`, and persists navigation by
 * writing partial state back to the viewport store via
 * useViewportStore().setViewportState(id, partial):
 *
 *  - viewMode absent / "list" (default): CapabilityList.
 *      * clicking a capability row   -> { viewMode: "detail", selectedCapability: <name> }
 *  - viewMode "detail": CapabilityDetail for state.selectedCapability.
 *      * unknown/missing capability  -> "Capability not found"
 *      * Playground button           -> { viewMode: "playground", selectedCapability: <name> }
 *      * back button                 -> { viewMode: "list", selectedCapability: null }
 *  - viewMode "playground": CapabilityPlayground for the selected capability.
 *      * back button                 -> { viewMode: "detail" } ONLY — the selected
 *        capability must be preserved so detail re-renders for the same one.
 *
 * Only boundaries are mocked: the @fangorn/react client (network) and
 * lucide icons missing from the shared manual mock. The real zustand
 * viewport store and the real child components are used, so the
 * assertions verify actual store mutations and rendered sub-views.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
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

// The shared lucide-react manual mock lacks a few icons used by the
// capability sub-views — extend it rather than replacing it.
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
    Send: actual.Send ?? icon("Send"),
    RotateCcw: actual.RotateCcw ?? icon("RotateCcw"),
  };
});

import { CapabilitiesViewport } from "@/components/viewports/capabilities-viewport";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import type { LayoutNode } from "@/lib/types/viewport-types";

// --- Fixtures ----------------------------------------------------------------

const VIEWPORT_ID = "vp-capabilities";

const capability = {
  id: "cap-1",
  name: "geo-classifier",
  endpoint_name: "geo-classifier-endpoint",
  model_name: "geo-model",
  model_ref: null,
  description: "Classifies vessels from AIS tracks",
  instructions: "",
  input_schema: {
    properties: { speed: { type: "number", description: "knots" } },
    required: ["speed"],
  },
  output_schema: {},
  dataset_ids: [],
  kind: "tabular",
  sample_input: null,
  eval_metrics: null,
  healthy: true,
  created_at: "2026-07-01T00:00:00Z",
  updated_at: "2026-07-01T00:00:00Z",
};

function primeClient() {
  mockInvokeTool.mockResolvedValue({
    content: [{ type: "text", text: JSON.stringify([capability]) }],
  });
}

function seedLayout(state: Record<string, unknown> = {}) {
  const layout: LayoutNode = {
    type: "viewport",
    id: VIEWPORT_ID,
    viewport: "capabilities",
    state,
  } as LayoutNode;
  useViewportStore.setState({ layout });
}

function nodeState(): Record<string, unknown> | undefined {
  const node = findNode(useViewportStore.getState().layout, VIEWPORT_ID);
  return node && node.type === "viewport" ? node.state : undefined;
}

function renderViewport(state?: Record<string, unknown>) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <CapabilitiesViewport id={VIEWPORT_ID} state={state} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  primeClient();
  seedLayout();
});

// --- List view (default) -----------------------------------------------------

describe("CapabilitiesViewport — list view (default)", () => {
  it("renders the capability list when no viewMode is set", async () => {
    renderViewport();

    expect(await screen.findByText("geo-classifier")).toBeInTheDocument();

    // Model-templates were folded into the plan/script viewport — no template
    // section renders here anymore.
    expect(
      screen.queryByText("Deploy capability from template"),
    ).not.toBeInTheDocument();
  });

  it("explicit viewMode 'list' renders the same view", async () => {
    renderViewport({ viewMode: "list" });
    expect(await screen.findByText("geo-classifier")).toBeInTheDocument();
  });

  it("clicking a capability row navigates to detail with that capability selected", async () => {
    const user = userEvent.setup();
    renderViewport();

    await user.click(await screen.findByText("geo-classifier"));

    expect(nodeState()).toMatchObject({
      viewMode: "detail",
      selectedCapability: "geo-classifier",
    });
  });
});

// --- Detail view --------------------------------------------------------------

describe("CapabilitiesViewport — capability detail", () => {
  it("renders the capability detail for the selected capability", async () => {
    renderViewport({ viewMode: "detail", selectedCapability: "geo-classifier" });

    expect(await screen.findByText("geo-classifier")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Playground/ }),
    ).toBeInTheDocument();
    // list-only content must not render
    expect(
      screen.queryByText("Deploy capability from template"),
    ).not.toBeInTheDocument();
  });

  it("shows 'Capability not found' when no capability is selected", () => {
    renderViewport({ viewMode: "detail" });
    expect(screen.getByText("Capability not found")).toBeInTheDocument();
  });

  it("Playground button switches to playground mode for the same capability", async () => {
    const user = userEvent.setup();
    seedLayout({ viewMode: "detail", selectedCapability: "geo-classifier" });
    renderViewport({ viewMode: "detail", selectedCapability: "geo-classifier" });

    await user.click(
      await screen.findByRole("button", { name: /Playground/ }),
    );

    expect(nodeState()).toMatchObject({
      viewMode: "playground",
      selectedCapability: "geo-classifier",
    });
  });

  it("back button resets to the list view and clears the selection", async () => {
    const user = userEvent.setup();
    seedLayout({
      viewMode: "detail",
      selectedCapability: "geo-classifier",
    });
    renderViewport({ viewMode: "detail", selectedCapability: "geo-classifier" });

    // header back button is icon-only — locate it via the mocked ArrowLeft icon
    const backIcon = await screen.findByTestId("lucide-arrowleft");
    await user.click(backIcon.closest("button")!);

    expect(nodeState()).toMatchObject({
      viewMode: "list",
      selectedCapability: null,
    });
  });
});

// --- Playground view ------------------------------------------------------------

describe("CapabilitiesViewport — playground", () => {
  it("renders the playground for the selected capability", async () => {
    renderViewport({
      viewMode: "playground",
      selectedCapability: "geo-classifier",
    });

    expect(await screen.findByText("Playground")).toBeInTheDocument();
    expect(screen.getByText("geo-classifier")).toBeInTheDocument();
  });

  it("back returns to detail while PRESERVING the selected capability", async () => {
    const user = userEvent.setup();
    seedLayout({ viewMode: "playground", selectedCapability: "geo-classifier" });
    renderViewport({
      viewMode: "playground",
      selectedCapability: "geo-classifier",
    });

    const backIcon = await screen.findByTestId("lucide-arrowleft");
    await user.click(backIcon.closest("button")!);

    const state = nodeState();
    expect(state).toMatchObject({ viewMode: "detail" });
    // goToDetail must NOT null the selection — detail re-opens the same capability
    expect(state?.selectedCapability).toBe("geo-classifier");
  });
});

/**
 * Contract under test: components/viewports/capabilities/capability-playground.tsx
 *
 * <CapabilityPlayground capabilityName onBack /> renders an invocation
 * playground for a single deployed capability:
 *
 * 1. Looks up the capability by name from useCapabilityList() (backed by the
 *    gateway tool "ListCapabilities" on server "roots-mlops-capabilities"). When no
 *    capability matches (null name, unknown name, or list still empty) it
 *    renders "Capability not found".
 * 2. Renders one labelled input row per key in input_schema.properties.
 *    Initial values come from sample_input (objects/arrays JSON-stringified,
 *    scalars stringified), else from the property's schema `default`, else "".
 *    number/integer properties render <input type="number">.
 * 3. Header shows the capability name and a back button that invokes onBack.
 * 4. "Use sample data" button appears only when sample_input is present and
 *    re-fills the form from the sample. "Clear" empties every field and
 *    removes any previous response.
 * 5. Submitting ("Send Prediction") invokes the capability via the gateway
 *    with only the non-empty fields, coerced by declared type:
 *    number/integer → Number (falls back to the raw string when NaN),
 *    boolean → value === "true", array/object → JSON.parse (falls back to the
 *    raw string on parse failure), string → passthrough.
 * 6. On success it renders an "OK" badge, an elapsed-ms readout, and the
 *    pretty-printed JSON response. On failure it renders an "Error" badge and
 *    the error message as {"error": ...}. While the mutation is pending the
 *    submit button is disabled and reads "Sending...".
 * 7. When the schema has no properties: "No input schema defined" is shown
 *    and the submit button is disabled.
 * 8. Switching capabilities remounts the form (key), resetting state.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { CapabilityPlayground } from "@/components/viewports/capabilities/capability-playground";

// The shared lucide-react manual mock does not export ArrowLeft/Send/RotateCcw;
// extend it (do not replace it) so the component can render.
jest.mock("lucide-react", () => {
  const ReactLib = require("react");
  const actual = jest.requireActual("lucide-react");
  const icon = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      ReactLib.createElement("svg", {
        "data-testid": `lucide-${name.toLowerCase()}`,
        ...props,
      });
    Icon.displayName = name;
    return Icon;
  };
  return {
    ...actual,
    ArrowLeft: actual.ArrowLeft ?? icon("ArrowLeft"),
    Send: actual.Send ?? icon("Send"),
    RotateCcw: actual.RotateCcw ?? icon("RotateCcw"),
  };
});

// Boundary mock: the Fangorn SDK client (network gateway).
const mockInvokeTool = jest.fn();
jest.mock("@fangorn/react", () => ({
  useFangorn: () => ({
    workspace: "ws-test",
    gateway: {
      invokeTool: (...args: unknown[]) => mockInvokeTool(...args),
    },
  }),
}));

function toolText(payload: unknown) {
  return { content: [{ type: "text", text: JSON.stringify(payload) }] };
}

function makeCapability(overrides: Record<string, unknown> = {}) {
  return {
    id: "cap-1",
    name: "predict-risk",
    endpoint_name: "predict-risk-ep",
    model_name: "risk-model",
    model_ref: null,
    description: "Predicts risk",
    instructions: "",
    input_schema: {
      properties: {
        region: { type: "string", description: "Region name" },
        count: { type: "integer", default: 5 },
        ratio: { type: "number", description: "Ratio value" },
        active: { type: "boolean", description: "Active flag" },
        tags: { type: "array", description: "Tag list" },
        geo: { type: "object", description: "Geo point" },
      },
    },
    output_schema: {},
    dataset_ids: [],
    kind: "tabular",
    sample_input: { region: "emea", active: true, geo: { lon: -122.4 } },
    eval_metrics: null,
    healthy: true,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

function setupList(capabilities: unknown[], invokeResult?: unknown) {
  mockInvokeTool.mockImplementation(async (_server, tool) => {
    if (tool === "ListCapabilities") return toolText(capabilities);
    if (invokeResult instanceof Error) throw invokeResult;
    return invokeResult ?? toolText({ ok: true });
  });
}

function renderPlayground(
  capabilityName: string | null,
  onBack: () => void = jest.fn(),
) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0, refetchInterval: false },
      mutations: { retry: false },
    },
  });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <CapabilityPlayground capabilityName={capabilityName} onBack={onBack} />
    </QueryClientProvider>,
  );
  return { ...view, queryClient };
}

async function waitForForm(name = "predict-risk") {
  await waitFor(() => {
    expect(screen.getByText(name)).toBeInTheDocument();
  });
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("CapabilityPlayground — capability lookup", () => {
  it("shows 'Capability not found' when name is null", () => {
    setupList([makeCapability()]);
    renderPlayground(null);
    expect(screen.getByText("Capability not found")).toBeInTheDocument();
  });

  it("shows 'Capability not found' when the name matches nothing", async () => {
    setupList([makeCapability()]);
    renderPlayground("nonexistent");
    // Even after the list resolves, no match → still not found.
    await waitFor(() => {
      expect(mockInvokeTool).toHaveBeenCalledWith(
        "roots-mlops-capabilities",
        "ListCapabilities",
        {},
      );
    });
    expect(screen.getByText("Capability not found")).toBeInTheDocument();
  });

  it("renders the playground form once the capability is found", async () => {
    setupList([makeCapability()]);
    renderPlayground("predict-risk");
    await waitForForm();
    expect(screen.getByText("Playground")).toBeInTheDocument();
    expect(screen.queryByText("Capability not found")).not.toBeInTheDocument();
  });
});

describe("CapabilityPlayground — form construction", () => {
  it("prefills fields from sample_input, then schema defaults, else empty", async () => {
    setupList([makeCapability()]);
    renderPlayground("predict-risk");
    await waitForForm();

    // sample values (scalar stringified, object JSON-stringified)
    expect(screen.getByPlaceholderText("Region name")).toHaveValue("emea");
    expect(screen.getByPlaceholderText("Active flag")).toHaveValue("true");
    expect(screen.getByPlaceholderText("Geo point")).toHaveValue(
      '{"lon":-122.4}',
    );
    // schema default (integer → number input)
    expect(screen.getByDisplayValue("5")).toHaveAttribute("type", "number");
    // no sample, no default → empty
    expect(screen.getByPlaceholderText("Ratio value")).toHaveValue(null);
    expect(screen.getByPlaceholderText("Tag list")).toHaveValue("");
  });

  it("renders each property key with its type as a row label", async () => {
    setupList([makeCapability()]);
    renderPlayground("predict-risk");
    await waitForForm();
    for (const key of ["region", "count", "ratio", "active", "tags", "geo"]) {
      expect(screen.getByText(key)).toBeInTheDocument();
    }
    expect(screen.getByText("integer")).toBeInTheDocument();
    expect(screen.getByText("boolean")).toBeInTheDocument();
  });

  it("shows 'No input schema defined' and disables submit when schema is empty", async () => {
    setupList([makeCapability({ input_schema: {}, sample_input: null })]);
    const onBack = jest.fn();
    renderPlayground("predict-risk", onBack);
    await waitForForm();

    expect(screen.getByText("No input schema defined")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Send Prediction/ }),
    ).toBeDisabled();
    // No sample data → no "Use sample data" button
    expect(screen.queryByText("Use sample data")).not.toBeInTheDocument();

    // Back button in the header invokes onBack
    const backBtn = screen
      .getByTestId("lucide-arrowleft")
      .closest("button") as HTMLButtonElement;
    await userEvent.click(backBtn);
    expect(onBack).toHaveBeenCalledTimes(1);
  });
});

describe("CapabilityPlayground — submission and coercion", () => {
  it("submits only non-empty fields, coerced by declared type, and renders OK response", async () => {
    setupList([makeCapability()], toolText({ score: 0.87 }));
    renderPlayground("predict-risk");
    await waitForForm();

    await userEvent.type(screen.getByPlaceholderText("Ratio value"), "3.5");
    // "[" is a key-descriptor delimiter for userEvent.type — paste JSON instead
    await userEvent.click(screen.getByPlaceholderText("Tag list"));
    await userEvent.paste('["a","b"]');

    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );

    await waitFor(() => {
      expect(screen.getByText("OK")).toBeInTheDocument();
    });

    const invocation = mockInvokeTool.mock.calls.find(
      (c) => c[1] === "predict-risk",
    );
    expect(invocation).toBeDefined();
    expect(invocation![0]).toBe("roots-mlops-capabilities");
    expect(invocation![2]).toEqual({
      region: "emea", // string passthrough
      count: 5, // integer default coerced to number
      ratio: 3.5, // number coerced
      active: true, // boolean "true" → true
      tags: ["a", "b"], // array JSON-parsed
      geo: { lon: -122.4 }, // object JSON-parsed
    });

    // Response body pretty-printed
    expect(screen.getByText(/"score": 0\.87/)).toBeInTheDocument();
    // Elapsed readout
    expect(screen.getByText(/^\d+ms$/)).toBeInTheDocument();
    expect(screen.queryByText("Error")).not.toBeInTheDocument();
  });

  it('coerces boolean "false" to false and keeps invalid JSON as raw string', async () => {
    setupList(
      [makeCapability({ sample_input: { active: false, tags: "not json" } })],
      toolText({ ok: 1 }),
    );
    renderPlayground("predict-risk");
    await waitForForm();

    expect(screen.getByPlaceholderText("Active flag")).toHaveValue("false");

    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );
    await waitFor(() => {
      expect(screen.getByText("OK")).toBeInTheDocument();
    });

    const invocation = mockInvokeTool.mock.calls.find(
      (c) => c[1] === "predict-risk",
    );
    expect(invocation![2]).toEqual({
      count: 5,
      active: false,
      tags: "not json",
    });
  });

  it("keeps the raw string when a number field does not parse to a number", async () => {
    setupList(
      [
        makeCapability({
          input_schema: { properties: { count: { type: "integer" } } },
          sample_input: { count: "abc" },
        }),
      ],
      toolText({ ok: 1 }),
    );
    renderPlayground("predict-risk");
    await waitForForm();

    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );
    await waitFor(() => {
      expect(screen.getByText("OK")).toBeInTheDocument();
    });

    const invocation = mockInvokeTool.mock.calls.find(
      (c) => c[1] === "predict-risk",
    );
    expect(invocation![2]).toEqual({ count: "abc" });
  });

  it("renders an Error badge and the error message when invocation fails", async () => {
    setupList([makeCapability()], {
      is_error: true,
      error_message: "endpoint exploded",
    });
    renderPlayground("predict-risk");
    await waitForForm();

    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );

    await waitFor(() => {
      expect(screen.getByText("Error")).toBeInTheDocument();
    });
    expect(screen.getByText(/"error": "endpoint exploded"/)).toBeInTheDocument();
    expect(screen.queryByText("OK")).not.toBeInTheDocument();
  });

  it("shows Sending... and disables submit while the invocation is pending", async () => {
    let resolveInvoke: (v: unknown) => void = () => {};
    mockInvokeTool.mockImplementation(async (_server, tool) => {
      if (tool === "ListCapabilities") return toolText([makeCapability()]);
      return new Promise((resolve) => {
        resolveInvoke = resolve;
      });
    });
    renderPlayground("predict-risk");
    await waitForForm();

    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );

    const pendingBtn = await screen.findByRole("button", {
      name: /Sending\.\.\./,
    });
    expect(pendingBtn).toBeDisabled();

    resolveInvoke(toolText({ done: true }));
    await waitFor(() => {
      expect(screen.getByText("OK")).toBeInTheDocument();
    });
    expect(
      screen.getByRole("button", { name: /Send Prediction/ }),
    ).toBeEnabled();
  });
});

describe("CapabilityPlayground — sample data and clear", () => {
  it("Clear empties all fields and removes the previous response; Use sample data restores sample values", async () => {
    setupList([makeCapability()], toolText({ score: 1 }));
    renderPlayground("predict-risk");
    await waitForForm();

    // Produce a response first
    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );
    await waitFor(() => {
      expect(screen.getByText("OK")).toBeInTheDocument();
    });

    await userEvent.click(screen.getByRole("button", { name: /Clear/ }));

    // Response cleared and every field emptied (including defaults)
    expect(screen.queryByText("OK")).not.toBeInTheDocument();
    expect(screen.queryByText("Response")).not.toBeInTheDocument();
    expect(screen.getByPlaceholderText("Region name")).toHaveValue("");
    expect(screen.getByPlaceholderText("Active flag")).toHaveValue("");
    expect(screen.getByPlaceholderText("Geo point")).toHaveValue("");

    // Refill from sample
    await userEvent.click(screen.getByText("Use sample data"));
    expect(screen.getByPlaceholderText("Region name")).toHaveValue("emea");
    expect(screen.getByPlaceholderText("Geo point")).toHaveValue(
      '{"lon":-122.4}',
    );
    // count has no sample value but has a default → restored to default
    expect(screen.getByDisplayValue("5")).toBeInTheDocument();
  });

  it("edited field values are what get submitted", async () => {
    setupList([makeCapability()], toolText({ ok: 1 }));
    renderPlayground("predict-risk");
    await waitForForm();

    const region = screen.getByPlaceholderText("Region name");
    await userEvent.clear(region);
    await userEvent.type(region, "apac");

    await userEvent.click(
      screen.getByRole("button", { name: /Send Prediction/ }),
    );
    await waitFor(() => {
      expect(screen.getByText("OK")).toBeInTheDocument();
    });

    const invocation = mockInvokeTool.mock.calls.find(
      (c) => c[1] === "predict-risk",
    );
    expect(invocation![2]).toMatchObject({ region: "apac" });
  });
});

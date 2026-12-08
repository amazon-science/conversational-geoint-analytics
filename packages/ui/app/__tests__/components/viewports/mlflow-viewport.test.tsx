/**
 * MLFlowViewport contract (components/viewports/mlflow-viewport.tsx)
 *
 * Embeds MLFlow via the hardened IFrameViewport, deriving the iframe URL
 * from runtime config (mlflowUrl) + viewport state:
 *
 *  - No mlflowUrl in runtime config -> renders a "MLFlow not configured"
 *    placeholder (mentions NEXT_PUBLIC_MLFLOW_URL) and NO iframe.
 *  - URL derivation precedence (first match wins):
 *      1. state.path                      -> <base><path>            (raw concat)
 *      2. state.runId AND experimentId    -> <base>/#/experiments/<exp>/runs/<run>
 *      3. state.experimentId              -> <base>/#/experiments/<exp>
 *      4. state.modelName AND modelVersion-> <base>/#/models/<enc(name)>/versions/<v>
 *      5. state.modelName                 -> <base>/#/models/<enc(name)>
 *      6. otherwise                       -> <base> (MLFlow home)
 *    modelName is URI-encoded; runId without experimentId falls through to
 *    lower-precedence rules.
 *  - The iframe is titled "MLFlow" and sandboxed with
 *    "allow-scripts allow-same-origin allow-forms".
 *  - allowedOrigins passed to IFrameViewport contains the URL's origin:
 *    window.location.origin for relative bases, otherwise the absolute
 *    base's origin — so the iframe actually renders (IFrameViewport blocks
 *    when the allowlist is empty).
 *
 * Boundaries mocked: runtime-config provider input (via the real provider),
 * auth + iframe bridge hooks (session/postMessage boundaries used inside
 * IFrameViewport). IFrameViewport itself is real, so assertions verify the
 * user-visible iframe.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

// --- Boundary mocks ---------------------------------------------------------

jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({ isAuthenticated: true, isLoading: false }),
}));

jest.mock("@/hooks/use-iframe-bridge", () => ({
  useIFrameBridge: jest.fn(() => ({ sendMessage: jest.fn() })),
}));

// The shared lucide-react manual mock does not include FlaskConical —
// extend it rather than replacing it.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactActual = jest.requireActual("react");
  const FlaskConical =
    actual.FlaskConical ??
    ((props: Record<string, unknown>) =>
      ReactActual.createElement("svg", {
        "data-testid": "lucide-flaskconical",
        ...props,
      }));
  return { ...actual, FlaskConical };
});

import { MLFlowViewport } from "@/components/viewports/mlflow-viewport";
import { RuntimeConfigProvider } from "@/components/providers/runtime-config-provider";
import { DEFAULT_RUNTIME_CONFIG } from "@/lib/runtime-config";

const BASE = "https://mlflow.internal";

function renderViewport(
  state?: Record<string, unknown>,
  mlflowUrl: string | null = BASE,
) {
  return render(
    <RuntimeConfigProvider
      config={{ ...DEFAULT_RUNTIME_CONFIG, mlflowUrl }}
    >
      <MLFlowViewport id="vp-mlflow" state={state} />
    </RuntimeConfigProvider>,
  );
}

const iframe = () => screen.getByTitle("MLFlow");

describe("MLFlowViewport — unconfigured", () => {
  it("shows the not-configured placeholder and no iframe when mlflowUrl is unset", () => {
    renderViewport(undefined, null);
    expect(screen.getByText("MLFlow not configured")).toBeInTheDocument();
    expect(
      screen.getByText(/NEXT_PUBLIC_MLFLOW_URL/),
    ).toBeInTheDocument();
    expect(screen.queryByTitle("MLFlow")).not.toBeInTheDocument();
  });
});

describe("MLFlowViewport — URL derivation", () => {
  it("renders the MLFlow home when state is empty", () => {
    renderViewport(undefined);
    expect(iframe()).toHaveAttribute("src", BASE);
  });

  it("uses an explicit path verbatim, taking precedence over everything else", () => {
    renderViewport({
      path: "/#/compare-runs?runs=a,b",
      experimentId: "exp-1",
      runId: "run-1",
      modelName: "m",
    });
    expect(iframe()).toHaveAttribute(
      "src",
      `${BASE}/#/compare-runs?runs=a,b`,
    );
  });

  it("deep-links to a run when both runId and experimentId are set", () => {
    renderViewport({ experimentId: "exp-42", runId: "run-7" });
    expect(iframe()).toHaveAttribute(
      "src",
      `${BASE}/#/experiments/exp-42/runs/run-7`,
    );
  });

  it("links to the experiment when only experimentId is set", () => {
    renderViewport({ experimentId: "exp-42" });
    expect(iframe()).toHaveAttribute("src", `${BASE}/#/experiments/exp-42`);
  });

  it("a runId WITHOUT an experimentId cannot address a run — falls back to home", () => {
    renderViewport({ runId: "run-7" });
    expect(iframe()).toHaveAttribute("src", BASE);
  });

  it("links to a model version when modelName and modelVersion are set", () => {
    renderViewport({ modelName: "geo classifier", modelVersion: "3" });
    expect(iframe()).toHaveAttribute(
      "src",
      `${BASE}/#/models/geo%20classifier/versions/3`,
    );
  });

  it("links to the model page when only modelName is set, URI-encoding it", () => {
    renderViewport({ modelName: "team/geo classifier" });
    expect(iframe()).toHaveAttribute(
      "src",
      `${BASE}/#/models/team%2Fgeo%20classifier`,
    );
  });

  it("experiment link outranks model link when both are present", () => {
    renderViewport({ experimentId: "exp-1", modelName: "m", modelVersion: "2" });
    expect(iframe()).toHaveAttribute("src", `${BASE}/#/experiments/exp-1`);
  });
});

describe("MLFlowViewport — iframe hardening handoff", () => {
  it("sandboxes the iframe with the expected token set", () => {
    renderViewport({ experimentId: "exp-1" });
    expect(iframe()).toHaveAttribute(
      "sandbox",
      "allow-scripts allow-same-origin allow-forms",
    );
  });

  it("allows the absolute base URL's origin so the iframe is not blocked", () => {
    renderViewport({ experimentId: "exp-1" });
    // If the allowlist were empty, IFrameViewport would render its
    // "No allowed origins configured" error instead of the iframe.
    expect(
      screen.queryByText("No allowed origins configured"),
    ).not.toBeInTheDocument();
    expect(iframe()).toBeInTheDocument();
  });

  it("supports a relative mlflow base by allowing the app's own origin", () => {
    renderViewport({ experimentId: "exp-1" }, "/mlflow");
    expect(
      screen.queryByText("No allowed origins configured"),
    ).not.toBeInTheDocument();
    expect(iframe()).toHaveAttribute("src", "/mlflow/#/experiments/exp-1");
  });
});

/**
 * GrafanaViewport contract (components/viewports/grafana-viewport.tsx)
 *
 * Grafana embedding through the hardened IFrameViewport, with the iframe URL
 * derived from runtime config (grafanaUrl) + viewport state.
 *
 * The component reads no auth: access control lives at the boundaries — the
 * viewport is platform-scoped (only the /admin pane's registry offers it) and
 * the gateway's platform-admin ext_authz gate protects the Grafana routes
 * themselves.
 *
 * Rendering:
 *  1. No grafanaUrl -> "Grafana not configured" placeholder mentioning
 *     NEXT_PUBLIC_GRAFANA_URL, no iframe.
 *  2. Otherwise -> an iframe titled "Grafana" with sandbox
 *     "allow-scripts allow-same-origin allow-forms" and the base URL's
 *     origin allow-listed (app origin for relative bases), so
 *     IFrameViewport does not block it.
 *
 * URL derivation (with a configured base):
 *  - state.path -> <base><path> verbatim, overriding everything else.
 *  - No dashboardUid -> plain <base> (Grafana home).
 *  - dashboardUid -> <base>/d/<uid>?orgId=<orgId ?? 1>&kiosk=
 *    plus from/to when present, plus var-<key>=<value> per variables entry.
 *  - panelId -> <base>/d/<uid>?viewPanel=<panelId> with the query params
 *    appended via "&" (single "?" in the URL).
 *
 * Boundary mocked: the iframe postMessage bridge hook. IFrameViewport and the
 * runtime-config provider are real, so assertions verify the user-visible
 * iframe element.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

// --- Boundary mocks ---------------------------------------------------------

// GrafanaViewport reads no auth, but IFrameViewport does (it refuses to embed
// for a signed-out session) and its @/hooks/auth import pulls in better-auth's
// ESM build, which jest cannot transform. Stub the boundary as an
// authenticated session — role is irrelevant here, which is the contract:
// nothing in this component branches on it.
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: { id: "u-1" },
    isLoading: false,
    isAuthenticated: true,
  }),
}));

jest.mock("@/hooks/use-iframe-bridge", () => ({
  useIFrameBridge: jest.fn(() => ({ sendMessage: jest.fn() })),
}));

import { GrafanaViewport } from "@/components/viewports/grafana-viewport";
import { RuntimeConfigProvider } from "@/components/providers/runtime-config-provider";
import { DEFAULT_RUNTIME_CONFIG } from "@/lib/runtime-config";

const BASE = "https://grafana.internal";

function renderViewport(
  state?: Record<string, unknown>,
  grafanaUrl: string | null = BASE,
) {
  return render(
    <RuntimeConfigProvider config={{ ...DEFAULT_RUNTIME_CONFIG, grafanaUrl }}>
      <GrafanaViewport id="vp-grafana" state={state} />
    </RuntimeConfigProvider>,
  );
}

const iframe = () => screen.getByTitle("Grafana");

// --- Configuration ------------------------------------------------------------

describe("GrafanaViewport — configuration", () => {
  it("shows the not-configured placeholder without a grafanaUrl", () => {
    renderViewport({ dashboardUid: "abc" }, null);

    expect(screen.getByText("Grafana not configured")).toBeInTheDocument();
    expect(screen.getByText(/NEXT_PUBLIC_GRAFANA_URL/)).toBeInTheDocument();
    expect(screen.queryByTitle("Grafana")).not.toBeInTheDocument();
  });

  it("renders the iframe when a base is configured", () => {
    renderViewport();
    expect(iframe()).toBeInTheDocument();
  });
});

// --- URL derivation ---------------------------------------------------------

describe("GrafanaViewport — URL derivation", () => {
  it("renders the Grafana home when state is empty", () => {
    renderViewport(undefined);
    expect(iframe()).toHaveAttribute("src", BASE);
  });

  it("uses an explicit path verbatim, overriding dashboardUid", () => {
    renderViewport({ path: "/explore?left=xyz", dashboardUid: "abc" });
    expect(iframe()).toHaveAttribute("src", `${BASE}/explore?left=xyz`);
  });

  it("builds a kiosk dashboard link with default orgId=1", () => {
    renderViewport({ dashboardUid: "abc" });
    expect(iframe()).toHaveAttribute("src", `${BASE}/d/abc?orgId=1&kiosk=`);
  });

  it("honors an explicit orgId", () => {
    renderViewport({ dashboardUid: "abc", orgId: 7 });
    expect(iframe()).toHaveAttribute("src", `${BASE}/d/abc?orgId=7&kiosk=`);
  });

  it("appends from/to time-range params when provided", () => {
    renderViewport({ dashboardUid: "abc", from: "now-6h", to: "now" });
    expect(iframe()).toHaveAttribute(
      "src",
      `${BASE}/d/abc?orgId=1&kiosk=&from=now-6h&to=now`,
    );
  });

  it("adds a var-<key> param per template variable", () => {
    renderViewport({
      dashboardUid: "abc",
      variables: { region: "eu-west-1", env: "prod" },
    });
    expect(iframe()).toHaveAttribute(
      "src",
      `${BASE}/d/abc?orgId=1&kiosk=&var-region=eu-west-1&var-env=prod`,
    );
  });

  it("targets a single panel via viewPanel and joins params with '&'", () => {
    renderViewport({ dashboardUid: "abc", panelId: 4, from: "now-1h" });
    const src = iframe().getAttribute("src")!;
    expect(src).toBe(`${BASE}/d/abc?viewPanel=4&orgId=1&kiosk=&from=now-1h`);
    // Exactly one "?" — panel URLs must not produce a second one.
    expect(src.split("?")).toHaveLength(2);
  });
});

// --- IFrame hardening handoff -------------------------------------------------

describe("GrafanaViewport — iframe hardening handoff", () => {
  it("sandboxes the iframe with the expected token set", () => {
    renderViewport({ dashboardUid: "abc" });
    expect(iframe()).toHaveAttribute(
      "sandbox",
      "allow-scripts allow-same-origin allow-forms",
    );
  });

  it("allow-lists the absolute base URL's origin so the iframe is not blocked", () => {
    renderViewport({ dashboardUid: "abc" });
    expect(
      screen.queryByText("No allowed origins configured"),
    ).not.toBeInTheDocument();
    expect(iframe()).toBeInTheDocument();
  });

  it("supports a relative grafana base by allowing the app's own origin", () => {
    renderViewport({ dashboardUid: "abc" }, "/grafana");
    expect(
      screen.queryByText("No allowed origins configured"),
    ).not.toBeInTheDocument();
    expect(iframe()).toHaveAttribute("src", "/grafana/d/abc?orgId=1&kiosk=");
  });
});

// A misconfigured base that is neither app-relative nor a parseable absolute
// URL yields no origin to allow-list, so IFrameViewport refuses the embed
// rather than loading an unverifiable frame.
describe("GrafanaViewport — unparseable base", () => {
  it("allow-lists nothing and refuses to embed", () => {
    renderViewport({ dashboardUid: "abc" }, "grafana.internal");

    expect(screen.queryByTitle("Grafana")).not.toBeInTheDocument();
  });
});

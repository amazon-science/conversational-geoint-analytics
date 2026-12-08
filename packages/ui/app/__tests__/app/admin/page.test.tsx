/**
 * Contract for app/admin/page.tsx (AdminPage):
 *
 * The platform-admin pane is composed of viewports, not bespoke chrome. It
 * renders a ViewportShell with `scope="platform"`, which is the whole mechanism:
 *
 * - The shell reads the PLATFORM viewport registry, so its type switcher offers
 *   only platform-administration surfaces. As the system grows, a new admin
 *   surface is one contribution with `scope: "platform"` — no page, no route.
 * - That scoping is also what keeps chat out. Not a denylist: chat is
 *   workspace-scoped, so it is simply not in this registry. An operator here is
 *   doing platform work, and an agent acting alongside a platform mutation would
 *   race those writes and blur whose action the audit trail recorded.
 * - It opens on `mcp-registry`; `llm-control` and `grafana` are the other
 *   platform surfaces the switcher reaches.
 * - The page owns the current type and passes `onTypeChange`. This shell is
 *   standalone — `admin-root` is not a node in the workspace layout tree — so
 *   the shell's store path would be a silent no-op and the switcher would
 *   appear to do nothing.
 *
 * Workspace administration — one workspace's membership — deliberately does NOT
 * live here. `members` stays workspace-scoped and gates its writes on workspace
 * ownership, because it sits on the other authorization axis.
 *
 * This page does no gating of its own: app/admin/layout.tsx holds the admin
 * guard (see __tests__/app/admin/layout.test.tsx) and Xylem re-checks regardless.
 *
 * ViewportShell is stubbed — its behaviour is pinned in its own tests, so this
 * asserts only the props the page hands over, which is where the scoping
 * decision actually lives.
 */

import React from "react";
import { act, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import type { ViewportType } from "@/lib/types/viewport-types";

const shellProps: Array<Record<string, unknown>> = [];

jest.mock("@/components/viewport/viewport-shell", () => ({
  ViewportShell: (props: Record<string, unknown>) => {
    shellProps.push(props);
    return <div data-testid="viewport-shell" />;
  },
}));

import AdminPage from "@/app/admin/page";

beforeEach(() => {
  shellProps.length = 0;
});

describe("AdminPage", () => {
  it("renders the viewport shell rather than bespoke chrome", () => {
    render(<AdminPage />);

    expect(screen.getByTestId("viewport-shell")).toBeInTheDocument();
  });

  it("scopes the shell to platform, which is what excludes chat", () => {
    render(<AdminPage />);

    // The regression guard for the whole design. If this reverts to the
    // workspace scope, the admin pane starts offering chat and every other
    // workspace viewport, and the two surfaces collapse back into one.
    expect(shellProps[0].scope).toBe("platform");
  });

  it("opens on the MCP registry, today's only platform viewport", () => {
    render(<AdminPage />);

    expect(shellProps[0].type).toBe("mcp-registry");
  });

  it("supplies onTypeChange, without which the switcher is inert here", () => {
    render(<AdminPage />);

    // The store path the shell falls back to keys on the viewport id, and
    // `admin-root` is not a node in the layout tree — dropping this prop makes
    // every selection a silent no-op.
    expect(typeof shellProps[0].onTypeChange).toBe("function");
  });

  it("owns the type, so a selection re-renders the shell on the new one", () => {
    render(<AdminPage />);

    act(() => {
      (shellProps[0].onTypeChange as (next: ViewportType) => void)(
        "llm-control",
      );
    });

    expect(shellProps[shellProps.length - 1].type).toBe("llm-control");
  });

  it("renders exactly one shell", () => {
    render(<AdminPage />);

    expect(shellProps).toHaveLength(1);
    expect(screen.getAllByTestId("viewport-shell")).toHaveLength(1);
  });
});

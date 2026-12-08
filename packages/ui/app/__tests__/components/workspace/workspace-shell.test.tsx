/**
 * WorkspaceShell contract (components/workspace/workspace-shell.tsx)
 *
 * Layout wrapper that either renders its children in a fill container or,
 * when there is no content, an empty-state placeholder. Observable contract:
 *
 * With children:
 *  - Renders the children; no "No content yet" placeholder.
 *
 * Without children (null/undefined or an empty array):
 *  - Renders the "No content yet" empty state with a Layers icon.
 *  - If the workspace store has an active workspace, its name is shown
 *    under the placeholder; otherwise no name is rendered.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

// The shared lucide-react manual mock does not include the Layers icon this
// component imports — extend it rather than replacing it.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const icon = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      ReactLib.createElement("svg", {
        "data-testid": `lucide-${name.toLowerCase()}`,
        ...props,
      });
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return { ...actual, Layers: actual.Layers ?? icon("Layers") };
});

import { WorkspaceShell } from "@/components/workspace/workspace-shell";
import { useWorkspaceStore } from "@/lib/store";

const WORKSPACE = {
  id: "ws-9",
  name: "Arctic Watch",
  workspace_type: "team",
  created_at: "2026-01-01T00:00:00Z",
  archived_at: null,
  settings: {},
} as never;

beforeEach(() => {
  useWorkspaceStore.setState({ activeWorkspaceId: null, activeWorkspace: null });
});

describe("with content", () => {
  it("renders children and no empty state", () => {
    render(
      <WorkspaceShell>
        <div>Mission board</div>
      </WorkspaceShell>,
    );
    expect(screen.getByText("Mission board")).toBeInTheDocument();
    expect(screen.queryByText("No content yet")).not.toBeInTheDocument();
  });

  it("does not treat a non-empty children array as empty", () => {
    render(
      <WorkspaceShell>
        {[<div key="a">Panel A</div>, <div key="b">Panel B</div>]}
      </WorkspaceShell>,
    );
    expect(screen.getByText("Panel A")).toBeInTheDocument();
    expect(screen.getByText("Panel B")).toBeInTheDocument();
    expect(screen.queryByText("No content yet")).not.toBeInTheDocument();
  });
});

describe("empty state", () => {
  it("shows the placeholder when children are null", () => {
    render(<WorkspaceShell>{null}</WorkspaceShell>);
    expect(screen.getByText("No content yet")).toBeInTheDocument();
  });

  it("shows the placeholder when children are an empty array", () => {
    render(<WorkspaceShell>{[]}</WorkspaceShell>);
    expect(screen.getByText("No content yet")).toBeInTheDocument();
  });

  it("omits the workspace name when no workspace is active", () => {
    render(<WorkspaceShell>{null}</WorkspaceShell>);
    expect(screen.queryByText("Arctic Watch")).not.toBeInTheDocument();
  });

  it("shows the active workspace name beneath the placeholder", () => {
    useWorkspaceStore.setState({
      activeWorkspaceId: "ws-9",
      activeWorkspace: WORKSPACE,
    });
    render(<WorkspaceShell>{null}</WorkspaceShell>);
    expect(screen.getByText("No content yet")).toBeInTheDocument();
    expect(screen.getByText("Arctic Watch")).toBeInTheDocument();
  });
});

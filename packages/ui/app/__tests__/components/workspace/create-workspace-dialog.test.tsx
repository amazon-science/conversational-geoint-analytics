/**
 * CreateWorkspaceDialog contract (components/workspace/create-workspace-dialog.tsx)
 *
 * A controlled dialog (open / onOpenChange props) for creating a workspace.
 * Observable contract:
 *
 * Rendering:
 *  - open=false -> nothing is rendered (no dialog title in the document).
 *  - open=true -> "Create workspace" title, description, a "Name" text input
 *    (maxLength 255), and Cancel / Create buttons. There is no type picker:
 *    a user only ever creates a team workspace ("Personal" is auto-provisioned
 *    and there are no public workspaces).
 *
 * Form behavior:
 *  - The Create button is disabled while the name is empty or whitespace-only,
 *    and enabled once a non-blank name is typed.
 *  - Submitting calls warden.createWorkspace with the TRIMMED name and
 *    workspace_type "team".
 *  - On success: the form resets (name cleared) and
 *    onOpenChange(false) is invoked.
 *  - While the mutation is pending the submit button reads "Creating..." and
 *    is disabled.
 *
 * Error handling:
 *  - A rejected mutation with an Error shows its message in a role="alert".
 *  - A rejected mutation with a non-Error shows the generic fallback text.
 *  - Dismissing the dialog (Cancel) resets the mutation, so reopening does
 *    not show a stale error, and clears the typed name.
 */

import React from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

const mockCreateWorkspace = jest.fn();
const mockClient = {
  warden: {
    createWorkspace: (...args: unknown[]) => mockCreateWorkspace(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

const mockPush = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

import { CreateWorkspaceDialog } from "@/components/workspace/create-workspace-dialog";

// --- Helpers ----------------------------------------------------------------

function renderDialog(props?: {
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const onOpenChange = props?.onOpenChange ?? jest.fn();
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  const view = render(
    <QueryClientProvider client={queryClient}>
      <CreateWorkspaceDialog
        open={props?.open ?? true}
        onOpenChange={onOpenChange}
      />
    </QueryClientProvider>,
  );
  return { ...view, onOpenChange, queryClient };
}

const nameInput = () => screen.getByLabelText("Name");
const createButton = () => screen.getByRole("button", { name: "Create" });

beforeEach(() => {
  jest.clearAllMocks();
  mockCreateWorkspace.mockResolvedValue({
    workspace: { id: "ws-new", name: "New WS" },
  });
});

// --- Rendering --------------------------------------------------------------

describe("rendering", () => {
  it("renders nothing when closed", () => {
    renderDialog({ open: false });
    expect(screen.queryByText("Create workspace")).not.toBeInTheDocument();
  });

  it("shows the title, description, name input and footer buttons when open", () => {
    renderDialog();
    expect(screen.getByText("Create workspace")).toBeInTheDocument();
    expect(
      screen.getByText("Set up a new workspace for your team or personal use."),
    ).toBeInTheDocument();
    expect(nameInput()).toHaveAttribute("maxlength", "255");
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(createButton()).toBeInTheDocument();
  });

  it("offers no workspace type choice: it creates team workspaces only", () => {
    renderDialog();
    for (const name of ["Team", "Personal", "Public"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });
});

// --- Form gating ------------------------------------------------------------

describe("submit gating", () => {
  it("disables Create while the name is empty", () => {
    renderDialog();
    expect(createButton()).toBeDisabled();
  });

  it("keeps Create disabled for whitespace-only names", async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.type(nameInput(), "   ");
    expect(createButton()).toBeDisabled();
    expect(mockCreateWorkspace).not.toHaveBeenCalled();
  });

  it("ignores a raw form submit while the name is blank (guard, not just the disabled button)", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = renderDialog();
    await user.type(nameInput(), "   ");
    // Bypass the disabled button (e.g. Enter key / programmatic submit),
    // then flush pending async work so a scheduled mutation would surface.
    await act(async () => {
      fireEvent.submit(nameInput().closest("form")!);
      await Promise.resolve();
    });
    expect(mockCreateWorkspace).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("enables Create once a real name is typed", async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.type(nameInput(), "Ops Team");
    expect(createButton()).toBeEnabled();
  });
});

// --- Submission -------------------------------------------------------------

describe("submission", () => {
  it("creates a team workspace with the trimmed name", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = renderDialog();

    await user.type(nameInput(), "  Ops Team  ");
    await user.click(createButton());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockCreateWorkspace).toHaveBeenCalledWith({
      name: "Ops Team",
      workspace_type: "team",
    });
    // Success navigates to the newly created workspace.
    expect(mockPush).toHaveBeenCalledWith("/workspace/ws-new");
    // Success resets the form (name cleared -> Create disabled again).
    expect(nameInput()).toHaveValue("");
    expect(createButton()).toBeDisabled();
  });

  it("shows 'Creating...' and disables submit while pending", async () => {
    const user = userEvent.setup();
    let resolveCreate!: (v: unknown) => void;
    mockCreateWorkspace.mockImplementation(
      () => new Promise((resolve) => (resolveCreate = resolve)),
    );
    const { onOpenChange } = renderDialog();

    await user.type(nameInput(), "Slow WS");
    await user.click(createButton());

    const pending = await screen.findByRole("button", { name: "Creating..." });
    expect(pending).toBeDisabled();
    expect(onOpenChange).not.toHaveBeenCalled();

    resolveCreate({ workspace: { id: "ws-slow" } });
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });
});

// --- Errors -----------------------------------------------------------------

describe("error handling", () => {
  it("shows the server error message in an alert and keeps the dialog open", async () => {
    const user = userEvent.setup();
    mockCreateWorkspace.mockRejectedValue(new Error("Name already exists"));
    const { onOpenChange } = renderDialog();

    await user.type(nameInput(), "Dup");
    await user.click(createButton());

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Name already exists");
    expect(onOpenChange).not.toHaveBeenCalled();
    // The typed name is preserved so the user can retry.
    expect(nameInput()).toHaveValue("Dup");
  });

  it("falls back to a generic message for non-Error rejections", async () => {
    const user = userEvent.setup();
    mockCreateWorkspace.mockRejectedValue("boom");
    renderDialog();

    await user.type(nameInput(), "Dup");
    await user.click(createButton());

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Failed to create workspace. Please try again.",
    );
  });

  it("clears the error and the name when the dialog is dismissed", async () => {
    const user = userEvent.setup();
    mockCreateWorkspace.mockRejectedValue(new Error("Name already exists"));

    const onOpenChange = jest.fn();
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false, gcTime: 0 },
        mutations: { retry: false },
      },
    });
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <CreateWorkspaceDialog open={true} onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );

    await user.type(nameInput(), "Dup");
    await user.click(createButton());
    await screen.findByRole("alert");

    // Dismiss via Cancel — parent then closes the dialog.
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    rerender(
      <QueryClientProvider client={queryClient}>
        <CreateWorkspaceDialog open={false} onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );

    // Reopen: no stale error, name cleared.
    rerender(
      <QueryClientProvider client={queryClient}>
        <CreateWorkspaceDialog open={true} onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(nameInput()).toHaveValue("");
  });
});

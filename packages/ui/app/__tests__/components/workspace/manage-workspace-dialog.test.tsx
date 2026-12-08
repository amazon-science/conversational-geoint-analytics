/**
 * ManageWorkspaceDialog contract (components/workspace/manage-workspace-dialog.tsx)
 *
 * A controlled dialog (workspaceId / open / onOpenChange props) for renaming or
 * deleting an existing workspace. Observable contract:
 *
 * Data loading:
 *  - When open, fetches the workspace via warden.getWorkspace(workspaceId).
 *  - While the workspace has not loaded yet, the dialog shows "Loading..."
 *    (no form, no title).
 *  - Once loaded, the form is initialized from the workspace: the name row
 *    shows the workspace name, the type picker highlights the workspace's
 *    type, and the Info section shows the ID and formatted created date.
 *  - If the workspace has archived_at set, an "Archived:" line is shown;
 *    otherwise it is absent.
 *
 * Name editing:
 *  - The name is shown read-only with a pencil "Edit name" button; clicking it
 *    swaps in a text input (maxLength 255) pre-filled with the current name.
 *  - Blurring the input returns to the read-only row, preserving edits.
 *
 * Type picker:
 *  - Shows Personal / Team buttons, ALL disabled (type is immutable),
 *    with an explanatory note.
 *
 * Save behavior:
 *  - Save is disabled while the name is blank and while the update is pending
 *    ("Saving...").
 *  - Submitting with a changed name calls warden.updateWorkspace(workspaceId,
 *    { name: <trimmed> }) and on success closes the dialog
 *    (onOpenChange(false)).
 *  - Submitting with an UNCHANGED name performs no network call and simply
 *    closes the dialog.
 *  - A whitespace-only name never triggers an update (guard on raw submit).
 *
 * Delete behavior:
 *  - A trash "Delete workspace" button reveals Confirm / Cancel controls
 *    (no immediate deletion).
 *  - Cancel returns to the trash icon without deleting.
 *  - Confirm calls warden.deleteWorkspace(workspaceId), shows "Deleting..."
 *    while pending, and closes the dialog on success.
 *
 * Refusals (Warden says no):
 *  - A refused rename or delete shows the server's reason (the response
 *    `detail`, decoded by apiErrorMessage, so a 422 validation list reads as
 *    its messages, not raw JSON) in an alert.
 *  - The dialog stays open and nothing is invalidated. A refused rename keeps
 *    the typed name in the field so it can be fixed and resubmitted; a
 *    refused delete keeps the workspace.
 *
 * Personal workspace:
 *  - No Delete is offered (Warden refuses it); renaming stays allowed.
 *
 * Close/reset:
 *  - The footer Cancel button closes the dialog and resets transient state
 *    (edit mode, delete confirmation), so reopening shows a fresh dialog
 *    re-initialized from the fetched workspace.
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

// The shared lucide-react manual mock is missing some icons this dialog uses
// (e.g. Pencil); extend it with a Proxy fallback so every icon resolves.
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

const mockGetWorkspace = jest.fn();
const mockUpdateWorkspace = jest.fn();
const mockDeleteWorkspace = jest.fn();
const mockClient = {
  warden: {
    getWorkspace: (...args: unknown[]) => mockGetWorkspace(...args),
    updateWorkspace: (...args: unknown[]) => mockUpdateWorkspace(...args),
    deleteWorkspace: (...args: unknown[]) => mockDeleteWorkspace(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

import { ManageWorkspaceDialog } from "@/components/workspace/manage-workspace-dialog";

// --- Fixtures / helpers -----------------------------------------------------

const WORKSPACE = {
  id: "ws-1",
  name: "Ops Team",
  workspace_type: "team",
  created_at: "2026-01-15T12:00:00Z",
  archived_at: null,
};

/** The shape the SDK's ApiError has: the server's detail plus the status. */
function refusal(message: string, status: number): Error {
  return Object.assign(new Error(message), { status });
}

function makeQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

function renderDialog(props?: {
  workspaceId?: string;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  queryClient?: QueryClient;
}) {
  const onOpenChange = props?.onOpenChange ?? jest.fn();
  const queryClient = props?.queryClient ?? makeQueryClient();
  const workspaceId = props?.workspaceId ?? "ws-1";
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ManageWorkspaceDialog
        workspaceId={workspaceId}
        open={props?.open ?? true}
        onOpenChange={onOpenChange}
      />
    </QueryClientProvider>,
  );
  return { ...view, onOpenChange, queryClient, workspaceId };
}

async function renderLoaded(props?: Parameters<typeof renderDialog>[0]) {
  const utils = renderDialog(props);
  await screen.findByText("Manage workspace");
  return utils;
}

const saveButton = () => screen.getByRole("button", { name: "Save" });
const editNameButton = () => screen.getByTitle("Edit name");
const deleteButton = () => screen.getByTitle("Delete workspace");

beforeEach(() => {
  jest.clearAllMocks();
  mockGetWorkspace.mockResolvedValue({ ...WORKSPACE });
  mockUpdateWorkspace.mockResolvedValue({ ...WORKSPACE });
  mockDeleteWorkspace.mockResolvedValue({});
});

// --- Loading & initialization -----------------------------------------------

describe("loading and initialization", () => {
  it("shows a loading state until the workspace query resolves", async () => {
    let resolveGet!: (v: unknown) => void;
    mockGetWorkspace.mockImplementation(
      () => new Promise((resolve) => (resolveGet = resolve)),
    );
    renderDialog();

    expect(screen.getByText("Loading...")).toBeInTheDocument();
    expect(screen.queryByText("Manage workspace")).not.toBeInTheDocument();

    await act(async () => {
      resolveGet({ ...WORKSPACE });
    });
    expect(await screen.findByText("Manage workspace")).toBeInTheDocument();
    expect(screen.queryByText("Loading...")).not.toBeInTheDocument();
    expect(mockGetWorkspace).toHaveBeenCalledWith("ws-1");
  });

  it("does not fetch while the dialog is closed", async () => {
    renderDialog({ open: false });
    // Flush microtasks; a disabled query must not fire.
    await act(async () => {
      await Promise.resolve();
    });
    expect(mockGetWorkspace).not.toHaveBeenCalled();
  });

  it("initializes the name, type and info section from the workspace", async () => {
    await renderLoaded();

    // Name row shows the workspace name (read-only view).
    expect(screen.getByText("Ops Team")).toBeInTheDocument();
    // Type picker highlights the workspace's type; all options disabled.
    const personal = screen.getByRole("button", { name: "Personal" });
    const team = screen.getByRole("button", { name: "Team" });
    for (const btn of [personal, team]) expect(btn).toBeDisabled();
    expect(team.className).toContain("bg-primary");
    expect(personal.className).not.toContain("bg-primary");
    expect(
      screen.queryByRole("button", { name: "Public" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText("Workspace type cannot be changed after creation."),
    ).toBeInTheDocument();

    // Info section.
    expect(screen.getByText("ws-1")).toBeInTheDocument();
    expect(
      screen.getByText(
        `Created: ${new Date(WORKSPACE.created_at).toLocaleDateString()}`,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Archived:/)).not.toBeInTheDocument();
  });

  it("shows the archived date when the workspace is archived", async () => {
    const archivedAt = "2026-03-02T08:00:00Z";
    mockGetWorkspace.mockResolvedValue({
      ...WORKSPACE,
      archived_at: archivedAt,
    });
    await renderLoaded();

    expect(
      screen.getByText(
        `Archived: ${new Date(archivedAt).toLocaleDateString()}`,
      ),
    ).toBeInTheDocument();
  });
});

// --- Name editing -----------------------------------------------------------

describe("name editing", () => {
  it("swaps the read-only name for an input when the pencil is clicked", async () => {
    const user = userEvent.setup();
    await renderLoaded();

    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
    await user.click(editNameButton());

    const input = screen.getByLabelText("Name");
    expect(input).toHaveValue("Ops Team");
    expect(input).toHaveAttribute("maxlength", "255");
  });

  it("returns to the read-only row on blur, keeping the edited value", async () => {
    const user = userEvent.setup();
    await renderLoaded();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "Renamed WS");
    fireEvent.blur(input);

    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
    expect(screen.getByText("Renamed WS")).toBeInTheDocument();
  });
});

// --- Save behavior ------------------------------------------------------------

describe("saving", () => {
  it("updates the workspace with the trimmed new name and closes on success", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = await renderLoaded();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "  Renamed WS  ");
    await user.click(saveButton());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockUpdateWorkspace).toHaveBeenCalledWith("ws-1", {
      name: "Renamed WS",
    });
    expect(mockUpdateWorkspace).toHaveBeenCalledTimes(1);
  });

  it("closes without any network call when the name is unchanged", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = await renderLoaded();

    await user.click(saveButton());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockUpdateWorkspace).not.toHaveBeenCalled();
  });

  it("treats a name that trims to the original as unchanged", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = await renderLoaded();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "  Ops Team  ");
    await user.click(saveButton());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockUpdateWorkspace).not.toHaveBeenCalled();
  });

  it("disables Save while the name is blank and ignores a raw submit", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = await renderLoaded();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "   ");
    expect(saveButton()).toBeDisabled();

    // Bypass the disabled button (Enter key / programmatic submit).
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
      await Promise.resolve();
    });
    expect(mockUpdateWorkspace).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("shows 'Saving...' and disables submit while the update is pending", async () => {
    const user = userEvent.setup();
    let resolveUpdate!: (v: unknown) => void;
    mockUpdateWorkspace.mockImplementation(
      () => new Promise((resolve) => (resolveUpdate = resolve)),
    );
    const { onOpenChange } = await renderLoaded();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "Slow rename");
    await user.click(saveButton());

    const pending = await screen.findByRole("button", { name: "Saving..." });
    expect(pending).toBeDisabled();
    expect(onOpenChange).not.toHaveBeenCalled();

    await act(async () => {
      resolveUpdate({ ...WORKSPACE, name: "Slow rename" });
    });
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("keeps the dialog open when the update fails", async () => {
    const user = userEvent.setup();
    mockUpdateWorkspace.mockRejectedValue(new Error("nope"));
    const { onOpenChange } = await renderLoaded();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "Renamed WS");
    await user.click(saveButton());

    await waitFor(() => expect(mockUpdateWorkspace).toHaveBeenCalled());
    // Back to idle (not "Saving..."), dialog never closed.
    expect(
      await screen.findByRole("button", { name: "Save" }),
    ).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});

// --- Delete behavior ----------------------------------------------------------

describe("deleting", () => {
  it("requires confirmation before deleting", async () => {
    const user = userEvent.setup();
    await renderLoaded();

    expect(
      screen.queryByRole("button", { name: "Confirm" }),
    ).not.toBeInTheDocument();

    await user.click(deleteButton());

    expect(mockDeleteWorkspace).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Confirm" })).toBeInTheDocument();
    expect(screen.queryByTitle("Delete workspace")).not.toBeInTheDocument();
  });

  it("cancelling the confirmation restores the trash button without deleting", async () => {
    const user = userEvent.setup();
    await renderLoaded();

    await user.click(deleteButton());
    // Two Cancel buttons exist now (delete-confirm + footer); the confirm
    // row's Cancel is the first one, adjacent to Confirm.
    const cancels = screen.getAllByRole("button", { name: "Cancel" });
    await user.click(cancels[0]);

    expect(mockDeleteWorkspace).not.toHaveBeenCalled();
    expect(screen.getByTitle("Delete workspace")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Confirm" }),
    ).not.toBeInTheDocument();
  });

  it("confirming deletes the workspace and closes the dialog", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = await renderLoaded();

    await user.click(deleteButton());
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockDeleteWorkspace).toHaveBeenCalledTimes(1);
  });

  it("shows 'Deleting...' and disables Confirm while the delete is pending", async () => {
    const user = userEvent.setup();
    let resolveDelete!: (v: unknown) => void;
    mockDeleteWorkspace.mockImplementation(
      () => new Promise((resolve) => (resolveDelete = resolve)),
    );
    const { onOpenChange } = await renderLoaded();

    await user.click(deleteButton());
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    const pending = await screen.findByRole("button", { name: "Deleting..." });
    expect(pending).toBeDisabled();
    expect(onOpenChange).not.toHaveBeenCalled();

    await act(async () => {
      resolveDelete({});
    });
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });
});

// --- Refusals -----------------------------------------------------------------

describe("refusals", () => {
  async function submitRename(newName: string) {
    const user = userEvent.setup();
    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, newName);
    await user.click(saveButton());
  }

  it("a refused rename shows the reason, keeps the draft and leaves the stored name", async () => {
    mockUpdateWorkspace.mockRejectedValue(
      refusal("Workspace manage permission required", 403),
    );
    const queryClient = makeQueryClient();
    const invalidate = jest.spyOn(queryClient, "invalidateQueries");
    const { onOpenChange } = await renderLoaded({ queryClient });

    await submitRename("Hijacked");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Workspace manage permission required",
    );
    expect(mockUpdateWorkspace).toHaveBeenCalledWith("ws-1", {
      name: "Hijacked",
    });
    // The draft stays in the field for a retry (Save blurred the input, so it
    // shows in the read-only row and re-opens pre-filled)...
    expect(screen.getByText("Hijacked")).toBeInTheDocument();
    await userEvent.setup().click(editNameButton());
    expect(screen.getByLabelText("Name")).toHaveValue("Hijacked");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    expect(onOpenChange).not.toHaveBeenCalled();
    // ...while the stored workspace (what the card and lists render) is
    // untouched: no refetch, and the cached record keeps its name.
    expect(invalidate).not.toHaveBeenCalled();
    expect(
      queryClient.getQueryData<{ name: string }>(["workspace", "ws-1"])?.name,
    ).toBe("Ops Team");
  });

  it("a 422 validation list reads as its messages, not raw JSON", async () => {
    // The SDK JSON-encodes a non-string `detail` into Error.message.
    const detail = JSON.stringify([
      {
        type: "string_too_long",
        loc: ["body", "name"],
        msg: "String should have at most 255 characters",
      },
    ]);
    mockUpdateWorkspace.mockRejectedValue(refusal(detail, 422));
    await renderLoaded();

    await submitRename("Too long");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "String should have at most 255 characters",
    );
    expect(alert).not.toHaveTextContent("string_too_long");
    expect(alert).not.toHaveTextContent("[");
  });

  it("a refused delete shows the server's reason and keeps the workspace", async () => {
    const user = userEvent.setup();
    mockDeleteWorkspace.mockRejectedValue(
      refusal("Workspace manage permission required", 403),
    );
    const queryClient = makeQueryClient();
    const invalidate = jest.spyOn(queryClient, "invalidateQueries");
    const { onOpenChange } = await renderLoaded({ queryClient });

    await user.click(deleteButton());
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Workspace manage permission required",
    );
    expect(mockDeleteWorkspace).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Manage workspace")).toBeInTheDocument();
    expect(screen.getByText("Ops Team")).toBeInTheDocument();
    expect(screen.getByText("ws-1")).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("clears the reason when the dialog is closed and reopened", async () => {
    mockUpdateWorkspace.mockRejectedValue(refusal("Nope", 403));
    const onOpenChange = jest.fn();
    const queryClient = makeQueryClient();
    const tree = (open: boolean) => (
      <QueryClientProvider client={queryClient}>
        <ManageWorkspaceDialog
          workspaceId="ws-1"
          open={open}
          onOpenChange={onOpenChange}
        />
      </QueryClientProvider>
    );
    const { rerender } = render(tree(true));
    await screen.findByText("Manage workspace");
    await submitRename("Hijacked");
    expect(await screen.findByRole("alert")).toHaveTextContent("Nope");

    const cancels = screen.getAllByRole("button", { name: "Cancel" });
    await userEvent.setup().click(cancels[cancels.length - 1]);
    rerender(tree(false));
    rerender(tree(true));
    await screen.findByText("Manage workspace");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

// --- Personal workspace -------------------------------------------------------

describe("personal workspace", () => {
  it("offers no Delete but can still be renamed", async () => {
    const user = userEvent.setup();
    mockGetWorkspace.mockResolvedValue({
      ...WORKSPACE,
      name: "My Space",
      workspace_type: "personal",
    });
    const { onOpenChange } = await renderLoaded();

    expect(screen.queryByTitle("Delete workspace")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Confirm" }),
    ).not.toBeInTheDocument();

    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "Renamed Space");
    await user.click(saveButton());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockUpdateWorkspace).toHaveBeenCalledWith("ws-1", {
      name: "Renamed Space",
    });
    expect(mockDeleteWorkspace).not.toHaveBeenCalled();
  });

  it("a team workspace still offers Delete", async () => {
    await renderLoaded();
    expect(deleteButton()).toBeInTheDocument();
  });
});

// --- Close & reset ------------------------------------------------------------

describe("closing and reset", () => {
  it("the footer Cancel button closes the dialog", async () => {
    const user = userEvent.setup();
    const { onOpenChange } = await renderLoaded();

    const cancels = screen.getAllByRole("button", { name: "Cancel" });
    await user.click(cancels[cancels.length - 1]);

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mockUpdateWorkspace).not.toHaveBeenCalled();
    expect(mockDeleteWorkspace).not.toHaveBeenCalled();
  });

  it("reopening after close resets edit mode, delete confirmation and the name", async () => {
    const user = userEvent.setup();
    const onOpenChange = jest.fn();
    const queryClient = makeQueryClient();
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <ManageWorkspaceDialog
          workspaceId="ws-1"
          open={true}
          onOpenChange={onOpenChange}
        />
      </QueryClientProvider>,
    );
    await screen.findByText("Manage workspace");

    // Dirty the transient state: edit the name, arm delete confirmation.
    await user.click(editNameButton());
    const input = screen.getByLabelText("Name");
    await user.clear(input);
    await user.type(input, "Scratch edits");
    await user.click(deleteButton());
    expect(screen.getByRole("button", { name: "Confirm" })).toBeInTheDocument();

    // Close via the footer Cancel (invokes internal reset + onOpenChange).
    const cancels = screen.getAllByRole("button", { name: "Cancel" });
    await user.click(cancels[cancels.length - 1]);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    rerender(
      <QueryClientProvider client={queryClient}>
        <ManageWorkspaceDialog
          workspaceId="ws-1"
          open={false}
          onOpenChange={onOpenChange}
        />
      </QueryClientProvider>,
    );

    // Reopen: fresh state, re-initialized from the (cached/fetched) workspace.
    rerender(
      <QueryClientProvider client={queryClient}>
        <ManageWorkspaceDialog
          workspaceId="ws-1"
          open={true}
          onOpenChange={onOpenChange}
        />
      </QueryClientProvider>,
    );
    await screen.findByText("Manage workspace");
    expect(screen.getByText("Ops Team")).toBeInTheDocument();
    expect(screen.queryByText("Scratch edits")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Confirm" }),
    ).not.toBeInTheDocument();
    expect(screen.getByTitle("Delete workspace")).toBeInTheDocument();
  });
});

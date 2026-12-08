/**
 * MembersViewport contract (components/viewports/members-viewport.tsx)
 *
 * Renders the member roster of a workspace and (for owners) member
 * management controls. Observable contract:
 *
 * Workspace resolution:
 *  - workspaceId comes from `state.workspaceId`, falling back to the
 *    active workspace in the workspace store.
 *  - Without any workspace id -> "No workspace selected" and no fetch.
 *
 * List rendering (via EntityList):
 *  - While members load -> "Loading...". On fetch error -> "Failed to load".
 *  - Empty roster -> "No members in this workspace".
 *  - Each row title falls back name -> email -> user_id.
 *  - Each row shows a role badge and "Joined <localized date>" meta;
 *    the email is shown in the meta row only when BOTH name and email exist.
 *  - The search box filters rows by name/email/role text.
 *
 * Owner gating (current user, from auth, has role "owner" in the roster):
 *  - Non-owners: no "Add" toolbar button, clicking a row shows no
 *    role editor / remove action.
 *  - Owners: "Add" button visible; clicking a member row toggles an
 *    inline actions row (current role, "Change" button, "Remove" action).
 *
 * Role change (owner only):
 *  - "Change" swaps the button for a <select>; because the current user
 *    is an owner it offers owner/member/viewer. Picking a role calls
 *    warden.updateMemberRole(wsId, userId, { role }) and, on success,
 *    the inline editor closes.
 *
 * Remove flow (owner only):
 *  - "Remove" opens a confirm bar naming the user id. "Confirm" calls
 *    warden.removeMember(wsId, userId) and the bar closes on success;
 *    "Cancel" closes without calling.
 *
 * Refused changes (owner only):
 *  - When Warden refuses an add, role change or removal, the server's
 *    message is shown in an alert until dismissed or the next change.
 *
 * Add-member form (owner only, opened via "Add"):
 *  - Typing fewer than 3 chars (trimmed) does not search; 3+ chars triggers
 *    warden.searchUsers(trimmed query) and shows a dropdown of matches
 *    EXCLUDING users already in the workspace.
 *  - The submit button is disabled until a user is selected from the
 *    dropdown. Selecting fills the input (email preferred) and hides
 *    the dropdown; the x button clears the selection.
 *  - Submitting calls warden.addMember(wsId, { user_id, role }) with the
 *    role chosen in the form select (default "viewer"); on success the
 *    form closes. "Cancel" closes the form without calling.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

// --- Boundary mocks ---------------------------------------------------------

const mockListMembers = jest.fn();
const mockAddMember = jest.fn();
const mockUpdateMemberRole = jest.fn();
const mockRemoveMember = jest.fn();
const mockSearchUsers = jest.fn();

const mockClient = {
  warden: {
    listMembers: (...args: unknown[]) => mockListMembers(...args),
    addMember: (...args: unknown[]) => mockAddMember(...args),
    updateMemberRole: (...args: unknown[]) => mockUpdateMemberRole(...args),
    removeMember: (...args: unknown[]) => mockRemoveMember(...args),
    searchUsers: (...args: unknown[]) => mockSearchUsers(...args),
  },
};

jest.mock("@fangorn/react", () => ({
  useFangorn: () => mockClient,
}));

// The shared lucide-react manual mock does not include the Users / UserPlus
// icons this viewport imports — extend it rather than replacing it.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const React = jest.requireActual("react");
  const icon = (name: string) => {
    const Icon = (props: Record<string, unknown>) =>
      React.createElement("svg", {
        "data-testid": `lucide-${name.toLowerCase()}`,
        ...props,
      });
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  return {
    ...actual,
    Users: actual.Users ?? icon("Users"),
    UserPlus: actual.UserPlus ?? icon("UserPlus"),
  };
});

// Auth boundary — controls which user is "me" (useUserProfile reads this).
let mockAuthUser: { id: string; name?: string; email?: string } | null = null;
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({ user: mockAuthUser, isLoading: false }),
}));

import { MembersViewport } from "@/components/viewports/members-viewport";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";

// --- Fixtures ---------------------------------------------------------------

const OWNER = {
  user_id: "u-owner",
  name: "Olive Owner",
  email: "olive@example.com",
  role: "owner" as const,
  joined_at: "2026-01-15T00:00:00Z",
};

const MEMBER = {
  user_id: "u-member",
  name: "Mia Member",
  email: "mia@example.com",
  role: "member" as const,
  joined_at: "2026-02-20T00:00:00Z",
};

// No name -> title should fall back to email; meta email hidden.
const VIEWER = {
  user_id: "u-viewer",
  email: "vic@example.com",
  role: "viewer" as const,
  joined_at: "2026-03-05T00:00:00Z",
};

const ROSTER = { items: [OWNER, MEMBER, VIEWER] };

function renderViewport(state?: Record<string, unknown>) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MembersViewport id="vp-1" state={state} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockAuthUser = { id: OWNER.user_id, name: OWNER.name, email: OWNER.email };
  mockListMembers.mockResolvedValue(ROSTER);
  useWorkspaceStore.setState({ activeWorkspaceId: null, activeWorkspace: null });
});

// --- Workspace resolution ---------------------------------------------------

describe("workspace resolution", () => {
  it("shows 'No workspace selected' and does not fetch without a workspace", () => {
    renderViewport();
    expect(screen.getByText("No workspace selected")).toBeInTheDocument();
    expect(mockListMembers).not.toHaveBeenCalled();
  });

  it("uses state.workspaceId to fetch members", async () => {
    renderViewport({ workspaceId: "ws-from-state" });
    await screen.findByText("Olive Owner");
    expect(mockListMembers).toHaveBeenCalledWith("ws-from-state");
  });

  it("falls back to the active workspace from the store", async () => {
    useWorkspaceStore.setState({ activeWorkspaceId: "ws-from-store" });
    renderViewport();
    await screen.findByText("Olive Owner");
    expect(mockListMembers).toHaveBeenCalledWith("ws-from-store");
  });
});

// --- List rendering ---------------------------------------------------------

describe("member list rendering", () => {
  it("shows a loading indicator while members load", () => {
    mockListMembers.mockReturnValue(new Promise(() => {}));
    renderViewport({ workspaceId: "ws-1" });
    expect(screen.getByText("Loading...")).toBeInTheDocument();
  });

  it("shows an error state when the fetch fails", async () => {
    mockListMembers.mockRejectedValue(new Error("boom"));
    renderViewport({ workspaceId: "ws-1" });
    expect(await screen.findByText("Failed to load")).toBeInTheDocument();
  });

  it("shows the empty message when there are no members", async () => {
    mockListMembers.mockResolvedValue({ items: [] });
    renderViewport({ workspaceId: "ws-1" });
    expect(
      await screen.findByText("No members in this workspace"),
    ).toBeInTheDocument();
  });

  it("renders titles with name -> email fallback, role badges and join dates", async () => {
    renderViewport({ workspaceId: "ws-1" });

    // Titles
    expect(await screen.findByText("Olive Owner")).toBeInTheDocument();
    expect(screen.getByText("Mia Member")).toBeInTheDocument();
    // VIEWER has no name -> email used as the title
    expect(screen.getByText("vic@example.com")).toBeInTheDocument();

    // Role badges
    expect(screen.getByText("owner")).toBeInTheDocument();
    expect(screen.getByText("member")).toBeInTheDocument();
    expect(screen.getByText("viewer")).toBeInTheDocument();

    // Meta: email shown only when both name and email exist. VIEWER's email
    // appears exactly once (as the title), not again in the meta row.
    expect(screen.getByText("olive@example.com")).toBeInTheDocument();
    expect(screen.getByText("mia@example.com")).toBeInTheDocument();
    expect(screen.getAllByText("vic@example.com")).toHaveLength(1);

    // Join dates use the same localization as the component
    expect(
      screen.getByText(
        `Joined ${new Date(MEMBER.joined_at).toLocaleDateString()}`,
      ),
    ).toBeInTheDocument();
  });

  it("filters members via the search box", async () => {
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.type(screen.getByPlaceholderText("Search members..."), "mia");

    expect(screen.getByText("Mia Member")).toBeInTheDocument();
    expect(screen.queryByText("Olive Owner")).not.toBeInTheDocument();
    expect(screen.queryByText("vic@example.com")).not.toBeInTheDocument();
  });
});

// --- Owner gating -----------------------------------------------------------

describe("owner gating", () => {
  it("hides Add and row actions from non-owners", async () => {
    mockAuthUser = { id: MEMBER.user_id };
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    expect(screen.queryByRole("button", { name: /add/i })).not.toBeInTheDocument();

    await user.click(screen.getByText("Mia Member"));
    expect(screen.queryByText("Change")).not.toBeInTheDocument();
    expect(screen.queryByText("Remove")).not.toBeInTheDocument();
  });

  it("lets owners toggle the inline actions row by clicking a member", async () => {
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    expect(screen.getByRole("button", { name: /add/i })).toBeInTheDocument();

    await user.click(screen.getByText("Mia Member"));
    expect(screen.getByText("Change")).toBeInTheDocument();
    expect(screen.getByText("Remove")).toBeInTheDocument();

    // Clicking the same row again collapses the editor
    await user.click(screen.getByText("Mia Member"));
    expect(screen.queryByText("Change")).not.toBeInTheDocument();
  });
});

// --- Role change ------------------------------------------------------------

describe("role change", () => {
  it("changes a member's role via the picker and closes the editor on success", async () => {
    mockUpdateMemberRole.mockResolvedValue({});
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByText("Mia Member"));
    await user.click(screen.getByText("Change"));

    const select = screen.getByRole("combobox");
    // Current user is an owner -> owner promotion is offered
    const options = within(select).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      "owner",
      "member",
      "viewer",
    ]);

    await user.selectOptions(select, "viewer");

    await waitFor(() =>
      expect(mockUpdateMemberRole).toHaveBeenCalledWith("ws-1", "u-member", {
        role: "viewer",
      }),
    );
    // Editor closed after successful update
    await waitFor(() =>
      expect(screen.queryByText("Change")).not.toBeInTheDocument(),
    );
  });
});

// --- Remove flow ------------------------------------------------------------

describe("remove flow", () => {
  it("confirms removal and calls removeMember, closing the bar on success", async () => {
    mockRemoveMember.mockResolvedValue({});
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByText("Mia Member"));
    await user.click(screen.getByText("Remove"));

    expect(screen.getByText(/from workspace\?/)).toBeInTheDocument();
    expect(screen.getByText("u-member")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Confirm" }));

    await waitFor(() =>
      expect(mockRemoveMember).toHaveBeenCalledWith("ws-1", "u-member"),
    );
    await waitFor(() =>
      expect(screen.queryByText(/from workspace\?/)).not.toBeInTheDocument(),
    );
  });

  it("cancel dismisses the confirm bar without removing", async () => {
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByText("Mia Member"));
    await user.click(screen.getByText("Remove"));
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByText(/from workspace\?/)).not.toBeInTheDocument();
    expect(mockRemoveMember).not.toHaveBeenCalled();
  });
});

// --- Add-member form --------------------------------------------------------

describe("add-member form", () => {
  const NEW_USER = { id: "u-new", email: "nina@example.com", name: "Nina New" };

  async function openForm(user: ReturnType<typeof userEvent.setup>) {
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");
    await user.click(screen.getByRole("button", { name: /add/i }));
    return screen.getByPlaceholderText("Search by email...");
  }

  // Both the toolbar and the form have an "Add" button; the form's submit is
  // the one that starts out disabled (it sits next to the search input).
  function getSubmit(input: HTMLElement) {
    const form = input.closest("div.shrink-0") as HTMLElement;
    return within(form).getByRole("button", { name: "Add" });
  }

  it("does not search below three characters and searches at three or more", async () => {
    mockSearchUsers.mockResolvedValue({ users: [NEW_USER] });
    const user = userEvent.setup();
    const input = await openForm(user);

    await user.type(input, " ni ");
    expect(mockSearchUsers).not.toHaveBeenCalled();

    await user.clear(input);
    await user.type(input, "nin");
    await waitFor(() => expect(mockSearchUsers).toHaveBeenCalledWith("nin"));
    expect(await screen.findByText("Nina New")).toBeInTheDocument();
    // Dropdown also shows the email alongside the name
    expect(screen.getByText("nina@example.com")).toBeInTheDocument();
  });

  it("excludes users who are already members from the dropdown", async () => {
    mockSearchUsers.mockResolvedValue({
      users: [
        { id: MEMBER.user_id, email: MEMBER.email, name: MEMBER.name },
        NEW_USER,
      ],
    });
    const user = userEvent.setup();
    const input = await openForm(user);

    await user.type(input, "mia");
    expect(await screen.findByText("Nina New")).toBeInTheDocument();
    // Existing member appears in the roster but NOT in the dropdown:
    // her email only ever renders once (the roster meta row).
    expect(screen.getAllByText("mia@example.com")).toHaveLength(1);
  });

  it("requires a selected user, then submits with the chosen role and closes", async () => {
    mockSearchUsers.mockResolvedValue({ users: [NEW_USER] });
    mockAddMember.mockResolvedValue({});
    const user = userEvent.setup();
    const input = await openForm(user);

    const submit = getSubmit(input);
    expect(submit).toBeDisabled();

    await user.type(input, "nina");
    await user.click(await screen.findByText("Nina New"));

    // Selecting fills the input with the email and hides the dropdown
    expect(input).toHaveValue("nina@example.com");
    expect(screen.queryByText("Nina New")).not.toBeInTheDocument();
    expect(submit).toBeEnabled();

    await user.selectOptions(screen.getByRole("combobox"), "member");
    await user.click(submit);

    await waitFor(() =>
      expect(mockAddMember).toHaveBeenCalledWith("ws-1", {
        user_id: "u-new",
        role: "member",
      }),
    );
    // Form closed on success
    await waitFor(() =>
      expect(
        screen.queryByPlaceholderText("Search by email..."),
      ).not.toBeInTheDocument(),
    );
  });

  it("the clear button resets the selection and re-disables submit", async () => {
    mockSearchUsers.mockResolvedValue({ users: [NEW_USER] });
    const user = userEvent.setup();
    const input = await openForm(user);

    await user.type(input, "nina");
    await user.click(await screen.findByText("Nina New"));
    await user.click(screen.getByRole("button", { name: "×" }));

    expect(input).toHaveValue("");
    expect(getSubmit(input)).toBeDisabled();
  });

  it("cancel closes the form without adding anyone", async () => {
    const user = userEvent.setup();
    await openForm(user);

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(
      screen.queryByPlaceholderText("Search by email..."),
    ).not.toBeInTheDocument();
    expect(mockAddMember).not.toHaveBeenCalled();
  });
});

// --- Refused changes --------------------------------------------------------

describe("refused changes", () => {
  it("shows why a removal was refused and closes the confirm bar", async () => {
    mockRemoveMember.mockRejectedValue(
      new Error("Cannot remove yourself. Add another owner first, then have them remove you."),
    );
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByText("Olive Owner"));
    await user.click(screen.getByText("Remove"));
    await user.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Cannot remove yourself",
    );
    expect(screen.queryByText(/from workspace\?/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("clears the refusal when the next change starts", async () => {
    mockRemoveMember
      .mockRejectedValueOnce(new Error("Cannot remove yourself"))
      .mockResolvedValueOnce(undefined);
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByText("Olive Owner"));
    await user.click(screen.getByText("Remove"));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot remove yourself");

    await user.click(screen.getByText("Remove"));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(mockRemoveMember).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows why a role change was refused", async () => {
    mockUpdateMemberRole.mockRejectedValue(new Error("Cannot demote the last owner"));
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByText("Olive Owner"));
    await user.click(screen.getByText("Change"));
    await user.selectOptions(screen.getByRole("combobox"), "member");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Cannot demote the last owner",
    );
  });

  it("shows why an add was refused and keeps the form open", async () => {
    mockSearchUsers.mockResolvedValue({
      users: [{ id: "u-new", email: "nina@example.com", name: "Nina New" }],
    });
    mockAddMember.mockRejectedValue(
      new Error("User u-new is already a member of this workspace"),
    );
    const user = userEvent.setup();
    renderViewport({ workspaceId: "ws-1" });
    await screen.findByText("Olive Owner");

    await user.click(screen.getByRole("button", { name: /add/i }));
    const input = screen.getByPlaceholderText("Search by email...");
    await user.type(input, "nina");
    await user.click(await screen.findByText("Nina New"));
    const form = input.closest("div.shrink-0") as HTMLElement;
    await user.click(within(form).getByRole("button", { name: "Add" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("already a member");
    expect(screen.getByPlaceholderText("Search by email...")).toBeInTheDocument();
  });
});

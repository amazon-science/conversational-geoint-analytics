/**
 * WorkspaceSkills contract (components/agent-context/workspace-skills.tsx)
 *
 * The skills one workspace's chat agent is offered, as a workspace viewport.
 *
 *  - The list shows platform skills (badge "Platform") and the workspace's own
 *    (badge "Workspace"); a workspace skill a platform skill now shadows gets
 *    a "Shadowed" badge.
 *  - Platform skills are always read-only: no toggle, no editor, and their
 *    instructions are never shown (the API withholds them).
 *  - Without `can_manage` the whole list is read-only: no New skill button, no
 *    toggles, no editor — a workspace skill opens to its read-only details.
 *  - With `can_manage` an owner creates, edits (only the changed fields, with
 *    the seeded `expected_revision`), toggles and deletes workspace skills.
 *  - A 409 stale revision shows the "changed by someone else" note, re-fetches,
 *    never re-fires the PATCH; Reload adopts their version. A name clash 409
 *    on create shows the server's message.
 *  - The cache is keyed on the active workspace.
 *
 * Boundaries mocked: the entmoot client and the auth session (a non-admin:
 * the pane must not depend on the platform role). The hooks, react-query and the
 * workspace store are real.
 */

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@fangorn/core";

const mockList = jest.fn();
const mockCreate = jest.fn();
const mockUpdate = jest.fn();
const mockDelete = jest.fn();
const mockAdminList = jest.fn();

jest.mock("@fangorn/react", () => ({
    useFangorn: () => ({
        entmoot: {
            listWorkspaceSkills: (...args: unknown[]) => mockList(...args),
            createWorkspaceSkill: (...args: unknown[]) => mockCreate(...args),
            updateWorkspaceSkill: (...args: unknown[]) => mockUpdate(...args),
            deleteWorkspaceSkill: (...args: unknown[]) => mockDelete(...args),
            listSkills: (...args: unknown[]) => mockAdminList(...args),
        },
    }),
}));

// admin-parts (shared with the admin panes) reaches usePermissions -> auth,
// whose better-auth ESM build jest cannot load. This pane never consults the
// platform role, so a plain non-admin session is enough.
jest.mock("@/hooks/auth", () => ({
    useAuth: () => ({
        user: { id: "u-1", name: "Jane", email: "j@example.com", role: "user" },
        isAuthenticated: true,
        isLoading: false,
        logout: jest.fn(),
    }),
}));

import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { WorkspaceSkillsViewport } from "@/components/agent-context/workspace-skills";

const PLATFORM = {
    name: "geo-basics",
    description: "Use for spatial questions",
    instructions: null,
    sdk_scopes: ["spatial"],
    lead_only: false,
    enabled: true,
    source: "platform",
    shadowed: false,
    revision: 7,
    created_by: null,
    updated_by: "admin",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-02T09:00:00Z",
};
const OURS = {
    name: "harbour-watch",
    description: "When asked about the harbour",
    instructions: "# Harbour\nCheck the AIS feed first.",
    sdk_scopes: [],
    lead_only: false,
    enabled: true,
    source: "workspace",
    shadowed: false,
    revision: 3,
    created_by: "owner-1",
    updated_by: "owner-1",
    created_at: "2026-11-01T09:00:00Z",
    updated_at: "2026-11-02T09:00:00Z",
};
const SHADOWED = {
    ...OURS,
    name: "geo-basics",
    description: "Our older geo playbook",
    instructions: "ours",
    shadowed: true,
    revision: 1,
};

function listOf(items: unknown[], canManage: boolean) {
    return { items, can_manage: canManage };
}

const CONFLICT = new ApiError(
    JSON.stringify({
        message: "stale revision",
        expected_revision: 3,
        current_revision: 4,
    }),
    409,
);

function renderPane() {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false, gcTime: 0 },
            mutations: { retry: false },
        },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <WorkspaceSkillsViewport id="v" />
        </QueryClientProvider>,
    );
}

function row(name: string, source: "platform" | "workspace") {
    const el = document.querySelector(
        `[data-testid="workspace-skill-row"][data-skill-name="${name}"][data-skill-source="${source}"]`,
    );
    if (!el) throw new Error(`no ${source} row ${name}`);
    return el as HTMLElement;
}

beforeEach(() => {
    jest.clearAllMocks();
    useWorkspaceStore.setState({ activeWorkspaceId: "ws-1" });
    mockList.mockResolvedValue(listOf([PLATFORM, OURS], true));
});

describe("WorkspaceSkills — list", () => {
    it("labels platform and workspace skills and never calls the admin route", async () => {
        renderPane();

        await screen.findByText("harbour-watch");
        expect(within(row("geo-basics", "platform")).getByText("Platform")).toBeInTheDocument();
        expect(
            within(row("harbour-watch", "workspace")).getByText("Workspace"),
        ).toBeInTheDocument();
        expect(screen.queryByText("Shadowed")).not.toBeInTheDocument();
        expect(mockAdminList).not.toHaveBeenCalled();
    });

    it("badges a workspace skill a platform skill shadows", async () => {
        mockList.mockResolvedValue(listOf([PLATFORM, SHADOWED, OURS], true));
        renderPane();

        await screen.findByText("harbour-watch");
        const shadowed = row("geo-basics", "workspace");
        expect(within(shadowed).getByText("Shadowed")).toBeInTheDocument();
        expect(
            within(shadowed).getByTestId("workspace-skill-shadowed"),
        ).toHaveAttribute("title", expect.stringMatching(/platform skill/));
        expect(
            within(row("geo-basics", "platform")).queryByText("Shadowed"),
        ).not.toBeInTheDocument();
    });

    it("says so when there are no skills", async () => {
        mockList.mockResolvedValue(listOf([], true));
        renderPane();
        expect(await screen.findByText("No skills.")).toBeInTheDocument();
    });

    it("shows a load failure", async () => {
        mockList.mockRejectedValue(new ApiError("boom", 500));
        renderPane();
        expect(await screen.findByText("boom")).toBeInTheDocument();
    });

    it("fetches nothing without an active workspace", () => {
        useWorkspaceStore.setState({ activeWorkspaceId: null });
        renderPane();
        expect(screen.getByText("No workspace selected.")).toBeInTheDocument();
        expect(mockList).not.toHaveBeenCalled();
    });
});

describe("WorkspaceSkills — platform skills are read-only", () => {
    it("has no toggle or editor even for an owner, and shows no playbook", async () => {
        renderPane();
        await screen.findByText("harbour-watch");

        expect(screen.queryByLabelText("Enable geo-basics")).not.toBeInTheDocument();
        await userEvent.click(within(row("geo-basics", "platform")).getByRole("button"));

        const details = within(row("geo-basics", "platform")).getByTestId(
            "workspace-skill-details",
        );
        expect(
            within(details).getByText("Managed by your platform administrators."),
        ).toBeInTheDocument();
        expect(within(details).getByText("spatial")).toBeInTheDocument();
        expect(screen.queryByLabelText("Instructions")).not.toBeInTheDocument();
        expect(screen.queryByTestId("workspace-skill-editor")).not.toBeInTheDocument();
    });
});

describe("WorkspaceSkills — non-owner", () => {
    beforeEach(() => {
        mockList.mockResolvedValue(listOf([PLATFORM, OURS], false));
    });

    it("offers no create, toggle or editor, and says it is read-only", async () => {
        renderPane();
        await screen.findByText("harbour-watch");

        expect(screen.getByTestId("workspace-skills-read-only")).toBeInTheDocument();
        expect(screen.queryByTestId("workspace-skills-new")).not.toBeInTheDocument();
        expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();

        await userEvent.click(within(row("harbour-watch", "workspace")).getByRole("button"));

        expect(screen.queryByTestId("workspace-skill-editor")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument();
        expect(
            within(row("harbour-watch", "workspace")).getByText(/Check the AIS feed first/),
        ).toBeInTheDocument();
        expect(screen.getByTestId("workspace-skills-pane")).toHaveAttribute(
            "data-can-manage",
            "false",
        );
    });
});

describe("WorkspaceSkills — owner create", () => {
    it("creates with the entered fields and opens the new skill's editor", async () => {
        const created = {
            ...OURS,
            name: "port-survey",
            description: "Surveys a port",
            instructions: "# Survey",
            sdk_scopes: ["spatial", "ml"],
            lead_only: true,
            revision: 1,
        };
        mockCreate.mockResolvedValue(created);
        renderPane();

        await userEvent.click(await screen.findByTestId("workspace-skills-new"));
        const form = within(screen.getByTestId("workspace-skill-create-form"));
        const create = form.getByRole("button", { name: "Create" });
        expect(create).toBeDisabled();

        await userEvent.type(form.getByLabelText("Name"), "port-survey");
        await userEvent.type(form.getByLabelText("Description"), "Surveys a port");
        await userEvent.type(form.getByLabelText("Instructions"), "# Survey");
        await userEvent.type(form.getByLabelText("SDK scopes"), "spatial, ml");
        await userEvent.click(form.getByLabelText("Lead only"));
        await userEvent.click(create);

        await waitFor(() =>
            expect(mockCreate).toHaveBeenCalledWith({
                name: "port-survey",
                description: "Surveys a port",
                instructions: "# Survey",
                sdk_scopes: ["spatial", "ml"],
                lead_only: true,
            }),
        );
        await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));
        expect(screen.queryByTestId("workspace-skill-create-form")).not.toBeInTheDocument();
    });

    it("shows a name clash inline and keeps the form", async () => {
        mockCreate.mockRejectedValue(
            new ApiError(
                JSON.stringify({
                    code: "SKILL_NAME_TAKEN",
                    message: "A skill named geo-basics already exists",
                }),
                409,
            ),
        );
        renderPane();

        await userEvent.click(await screen.findByTestId("workspace-skills-new"));
        const form = within(screen.getByTestId("workspace-skill-create-form"));
        await userEvent.type(form.getByLabelText("Name"), "geo-basics");
        await userEvent.click(form.getByRole("button", { name: "Create" }));

        expect(
            await form.findByText("A skill named geo-basics already exists"),
        ).toBeInTheDocument();
        expect(screen.queryByText(/Changed by someone else/)).not.toBeInTheDocument();
        expect(form.getByLabelText("Name")).toHaveValue("geo-basics");
    });
});

describe("WorkspaceSkills — owner edit", () => {
    async function openOurs() {
        renderPane();
        await userEvent.click(await screen.findByText("harbour-watch"));
        return within(screen.getByTestId("workspace-skill-editor"));
    }

    it("saves only the changed fields with the seeded revision", async () => {
        mockUpdate.mockResolvedValue({
            ...OURS,
            description: "New trigger",
            revision: 4,
        });
        const editor = await openOurs();

        expect(editor.getByLabelText("Instructions")).toHaveValue(OURS.instructions);
        const description = editor.getByLabelText("Description");
        await userEvent.clear(description);
        await userEvent.type(description, "New trigger");
        await userEvent.click(editor.getByRole("button", { name: "Save" }));

        await waitFor(() =>
            expect(mockUpdate).toHaveBeenCalledWith("harbour-watch", {
                expected_revision: 3,
                description: "New trigger",
            }),
        );
        expect(await screen.findByText(/revision 4/)).toBeInTheDocument();
    });

    it("a 409 keeps the draft, never retries, and Reload adopts their version", async () => {
        mockUpdate.mockRejectedValue(CONFLICT);
        const theirs = { ...OURS, description: "Their trigger", revision: 4 };
        mockList
            .mockResolvedValueOnce(listOf([PLATFORM, OURS], true))
            .mockResolvedValue(listOf([PLATFORM, theirs], true));
        const editor = await openOurs();

        const description = editor.getByLabelText("Description");
        await userEvent.clear(description);
        await userEvent.type(description, "Mine");
        await userEvent.click(editor.getByRole("button", { name: "Save" }));

        expect(await screen.findByText(/Changed by someone else/)).toBeInTheDocument();
        expect(description).toHaveValue("Mine");
        expect(mockUpdate).toHaveBeenCalledTimes(1);
        await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2));

        await userEvent.click(screen.getByRole("button", { name: "Reload" }));
        expect(screen.getByLabelText("Description")).toHaveValue("Their trigger");
        expect(screen.getByText(/revision 4/)).toBeInTheDocument();
        expect(screen.queryByText(/Changed by someone else/)).not.toBeInTheDocument();
    });

    it("toggle PATCHes enabled with the row's expected revision", async () => {
        mockUpdate.mockResolvedValue({ ...OURS, enabled: false, revision: 4 });
        renderPane();

        await userEvent.click(await screen.findByLabelText("Enable harbour-watch"));

        await waitFor(() =>
            expect(mockUpdate).toHaveBeenCalledWith("harbour-watch", {
                expected_revision: 3,
                enabled: false,
            }),
        );
    });

    it("deletes in two steps and closes the editor", async () => {
        mockDelete.mockResolvedValue(undefined);
        mockList
            .mockResolvedValueOnce(listOf([PLATFORM, OURS], true))
            .mockResolvedValue(listOf([PLATFORM], true));
        const editor = await openOurs();

        await userEvent.click(editor.getByTestId("workspace-skill-delete"));
        expect(mockDelete).not.toHaveBeenCalled();
        await userEvent.click(editor.getByTestId("workspace-skill-delete-confirm"));

        await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("harbour-watch"));
        await waitFor(() =>
            expect(screen.queryByText("harbour-watch")).not.toBeInTheDocument(),
        );
        expect(screen.queryByTestId("workspace-skill-editor")).not.toBeInTheDocument();
    });

    it("shows a delete failure inline", async () => {
        mockDelete.mockRejectedValue(new ApiError("Skill not found", 404));
        const editor = await openOurs();

        await userEvent.click(editor.getByTestId("workspace-skill-delete"));
        await userEvent.click(editor.getByTestId("workspace-skill-delete-confirm"));

        expect(await screen.findByText("Skill not found")).toBeInTheDocument();
    });
});

describe("WorkspaceSkills — workspace scoping", () => {
    it("re-fetches when the active workspace changes", async () => {
        renderPane();
        await screen.findByText("harbour-watch");
        expect(mockList).toHaveBeenCalledTimes(1);

        mockList.mockResolvedValue(listOf([PLATFORM], false));
        useWorkspaceStore.setState({ activeWorkspaceId: "ws-2" });

        await waitFor(() =>
            expect(screen.queryByText("harbour-watch")).not.toBeInTheDocument(),
        );
        expect(mockList).toHaveBeenCalledTimes(2);
        expect(screen.queryByTestId("workspace-skills-new")).not.toBeInTheDocument();
    });
});

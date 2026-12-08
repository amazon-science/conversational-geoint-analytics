/**
 * SkillsControl contract (components/agent-context/skills-control.tsx)
 *
 * The platform skill catalogue as a viewport, gated on `can('platform:admin')`.
 *
 *  - The list shows every skill with its origin (Built-in / Custom), a
 *    Modified badge for an edited built-in, and an enabled toggle.
 *  - Toggling PATCHes `enabled` with the row's `expected_revision`.
 *  - Saving an edit PATCHes ONLY the changed fields, with the revision the
 *    editor was seeded from.
 *  - A 409 stale revision shows the "changed by someone else" note, re-fetches
 *    the list, and never re-fires the PATCH; Reload adopts their version.
 *  - A built-in offers Reset (two-step) and never Delete; a custom skill
 *    offers Delete (two-step) and never Reset.
 *  - Validation is the server's: a 422 or a name clash is shown inline with
 *    its message.
 *
 * Boundaries mocked: the entmoot client and the auth session. The hooks and
 * react-query are real, so capability-to-request wiring is exercised.
 */

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@fangorn/core";

const mockListSkills = jest.fn();
const mockCreateSkill = jest.fn();
const mockUpdateSkill = jest.fn();
const mockResetSkill = jest.fn();
const mockDeleteSkill = jest.fn();

jest.mock("@fangorn/react", () => ({
    useFangorn: () => ({
        entmoot: {
            listSkills: (...args: unknown[]) => mockListSkills(...args),
            createSkill: (...args: unknown[]) => mockCreateSkill(...args),
            updateSkill: (...args: unknown[]) => mockUpdateSkill(...args),
            resetSkill: (...args: unknown[]) => mockResetSkill(...args),
            deleteSkill: (...args: unknown[]) => mockDeleteSkill(...args),
        },
    }),
}));

let mockRole = "admin";
jest.mock("@/hooks/auth", () => ({
    useAuth: () => ({
        user: { id: "u-1", name: "Jane", email: "j@example.com", role: mockRole },
        isAuthenticated: true,
        isLoading: false,
        logout: jest.fn(),
    }),
}));

import { SkillsControlViewport } from "@/components/agent-context/skills-control";

const BUILTIN = {
    name: "geo-basics",
    description: "Use for spatial questions",
    instructions: "# Geo\nSteps",
    sdk_scopes: ["spatial"],
    lead_only: false,
    enabled: true,
    origin: "builtin",
    is_modified: true,
    revision: 3,
    updated_by: "duncan",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-02T09:00:00Z",
};
const CUSTOM = {
    ...BUILTIN,
    name: "my-skill",
    description: "A custom playbook",
    instructions: "Do it",
    sdk_scopes: [],
    origin: "custom",
    is_modified: false,
    enabled: false,
    revision: 1,
    updated_by: null,
};

const CONFLICT = new ApiError(
    JSON.stringify({
        message: "stale revision",
        expected_revision: 3,
        current_revision: 4,
    }),
    409,
);

function renderControl() {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false, gcTime: 0 },
            mutations: { retry: false },
        },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <SkillsControlViewport id="v" />
        </QueryClientProvider>,
    );
}

async function openSkill(name: string) {
    await userEvent.click(await screen.findByText(name));
}

beforeEach(() => {
    jest.clearAllMocks();
    mockRole = "admin";
    mockListSkills.mockResolvedValue([BUILTIN, CUSTOM]);
});

describe("SkillsControl — gate", () => {
    it("fails closed for a non-admin and never fetches", () => {
        mockRole = "user";
        renderControl();

        expect(
            screen.getByText("Platform administrator capability required."),
        ).toBeInTheDocument();
        expect(screen.queryByText("New skill")).not.toBeInTheDocument();
        expect(mockListSkills).not.toHaveBeenCalled();
    });
});

describe("SkillsControl — list", () => {
    it("shows origin, modified, description and enabled state", async () => {
        renderControl();

        await screen.findByText("geo-basics");
        expect(screen.getByText("Built-in")).toBeInTheDocument();
        expect(screen.getByText("Custom")).toBeInTheDocument();
        expect(screen.getAllByText("Modified")).toHaveLength(1);
        expect(screen.getByText("A custom playbook")).toBeInTheDocument();
        expect(screen.getByLabelText("Enable geo-basics")).toBeChecked();
        expect(screen.getByLabelText("Enable my-skill")).not.toBeChecked();
    });

    it("says so when there are no skills", async () => {
        mockListSkills.mockResolvedValue([]);
        renderControl();
        expect(await screen.findByText("No skills.")).toBeInTheDocument();
    });

    it("shows a load failure", async () => {
        mockListSkills.mockRejectedValue(new ApiError("boom", 500));
        renderControl();
        expect(await screen.findByText("boom")).toBeInTheDocument();
    });

    it("toggle PATCHes enabled with the row's expected revision", async () => {
        mockUpdateSkill.mockResolvedValue({ ...CUSTOM, enabled: true });
        renderControl();

        await userEvent.click(await screen.findByLabelText("Enable my-skill"));

        await waitFor(() =>
            expect(mockUpdateSkill).toHaveBeenCalledWith("my-skill", {
                expected_revision: 1,
                enabled: true,
            }),
        );
        expect(screen.queryByLabelText("Instructions")).not.toBeInTheDocument();
    });

    it("a toggle 409 shows the conflict note and re-fetches", async () => {
        mockUpdateSkill.mockRejectedValue(CONFLICT);
        renderControl();

        await userEvent.click(await screen.findByLabelText("Enable geo-basics"));

        expect(
            await screen.findByText(/Changed by someone else/),
        ).toBeInTheDocument();
        await waitFor(() => expect(mockListSkills).toHaveBeenCalledTimes(2));
        expect(mockUpdateSkill).toHaveBeenCalledTimes(1);

        await userEvent.click(screen.getByRole("button", { name: "Reload" }));
        expect(
            screen.queryByText(/Changed by someone else/),
        ).not.toBeInTheDocument();
    });
});

describe("SkillsControl — editor", () => {
    it("saves only the changed fields with the seeded revision", async () => {
        mockUpdateSkill.mockResolvedValue({
            ...BUILTIN,
            description: "New trigger",
            sdk_scopes: ["spatial", "ml"],
            lead_only: true,
            revision: 4,
        });
        renderControl();
        await openSkill("geo-basics");

        const description = screen.getByLabelText("Description");
        await userEvent.clear(description);
        await userEvent.type(description, "New trigger");
        const scopes = screen.getByLabelText("SDK scopes");
        await userEvent.clear(scopes);
        await userEvent.type(scopes, "spatial ml");
        await userEvent.click(screen.getByLabelText("Lead only"));
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        await waitFor(() =>
            expect(mockUpdateSkill).toHaveBeenCalledWith("geo-basics", {
                expected_revision: 3,
                description: "New trigger",
                sdk_scopes: ["spatial", "ml"],
                lead_only: true,
            }),
        );
        expect(await screen.findByText(/revision 4/)).toBeInTheDocument();
    });

    it("sends edited instructions and can discard a draft", async () => {
        mockUpdateSkill.mockResolvedValue({ ...BUILTIN, revision: 4 });
        renderControl();
        await openSkill("geo-basics");

        const save = screen.getByRole("button", { name: "Save" });
        expect(save).toBeDisabled();

        const instructions = screen.getByLabelText("Instructions");
        await userEvent.type(instructions, "!");
        expect(save).toBeEnabled();
        await userEvent.click(screen.getByRole("button", { name: "Discard" }));
        expect(instructions).toHaveValue(BUILTIN.instructions);
        expect(save).toBeDisabled();

        await userEvent.type(instructions, "!");
        await userEvent.click(save);
        await waitFor(() =>
            expect(mockUpdateSkill).toHaveBeenCalledWith("geo-basics", {
                expected_revision: 3,
                instructions: `${BUILTIN.instructions}!`,
            }),
        );
    });

    it("a 409 keeps the draft, never retries, and Reload adopts their version", async () => {
        mockUpdateSkill.mockRejectedValue(CONFLICT);
        const theirs = { ...BUILTIN, description: "Their trigger", revision: 4 };
        mockListSkills
            .mockResolvedValueOnce([BUILTIN, CUSTOM])
            .mockResolvedValue([theirs, CUSTOM]);
        renderControl();
        await openSkill("geo-basics");

        const description = screen.getByLabelText("Description");
        await userEvent.clear(description);
        await userEvent.type(description, "Mine");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(
            await screen.findByText(/Changed by someone else/),
        ).toBeInTheDocument();
        expect(description).toHaveValue("Mine");
        expect(mockUpdateSkill).toHaveBeenCalledTimes(1);
        await waitFor(() => expect(mockListSkills).toHaveBeenCalledTimes(2));

        await userEvent.click(screen.getByRole("button", { name: "Reload" }));
        expect(screen.getByLabelText("Description")).toHaveValue(
            "Their trigger",
        );
        expect(screen.getByText(/revision 4/)).toBeInTheDocument();
    });

    it("shows Saving... while the PATCH is in flight", async () => {
        mockUpdateSkill.mockReturnValue(new Promise(() => {}));
        renderControl();
        await openSkill("geo-basics");

        await userEvent.type(screen.getByLabelText("Instructions"), "!");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(
            await screen.findByRole("button", { name: "Saving..." }),
        ).toBeDisabled();
    });

    it("shows a 422 size-limit message inline", async () => {
        mockUpdateSkill.mockRejectedValue(
            new ApiError("Instructions exceed 20000 characters", 422),
        );
        renderControl();
        await openSkill("geo-basics");

        await userEvent.type(screen.getByLabelText("Instructions"), "more");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(
            await screen.findByText("Instructions exceed 20000 characters"),
        ).toBeInTheDocument();
    });

    it("a reset 409 shows the conflict note and Reload adopts their version", async () => {
        mockResetSkill.mockRejectedValue(CONFLICT);
        const theirs = { ...BUILTIN, description: "Their trigger", revision: 4 };
        mockListSkills
            .mockResolvedValueOnce([BUILTIN, CUSTOM])
            .mockResolvedValue([theirs, CUSTOM]);
        renderControl();
        await openSkill("geo-basics");

        await userEvent.click(
            screen.getByRole("button", { name: /Reset to default/ }),
        );
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm reset" }),
        );

        expect(
            await screen.findByText(/Changed by someone else/),
        ).toBeInTheDocument();
        expect(mockResetSkill).toHaveBeenCalledTimes(1);
        await waitFor(() => expect(mockListSkills).toHaveBeenCalledTimes(2));

        await userEvent.click(screen.getByRole("button", { name: "Reload" }));
        expect(screen.getByLabelText("Description")).toHaveValue(
            "Their trigger",
        );
        expect(
            screen.queryByText(/Changed by someone else/),
        ).not.toBeInTheDocument();
    });

    it("an own toggle rebases the open editor and keeps the draft", async () => {
        const toggled = { ...BUILTIN, enabled: false, revision: 4 };
        mockUpdateSkill
            .mockResolvedValueOnce(toggled)
            .mockResolvedValueOnce({ ...toggled, description: "Mine", revision: 5 });
        mockListSkills
            .mockResolvedValueOnce([BUILTIN, CUSTOM])
            .mockResolvedValue([toggled, CUSTOM]);
        renderControl();
        await openSkill("geo-basics");

        const description = screen.getByLabelText("Description");
        await userEvent.clear(description);
        await userEvent.type(description, "Mine");
        await userEvent.click(screen.getByLabelText("Enable geo-basics"));
        expect(await screen.findByText(/revision 4/)).toBeInTheDocument();
        expect(description).toHaveValue("Mine");

        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        await waitFor(() =>
            expect(mockUpdateSkill).toHaveBeenLastCalledWith("geo-basics", {
                expected_revision: 4,
                description: "Mine",
            }),
        );
        expect(
            screen.queryByText(/Changed by someone else/),
        ).not.toBeInTheDocument();
    });

    it("a toggle result with someone else's content edit leaves the base stale", async () => {
        mockUpdateSkill.mockResolvedValueOnce({
            ...BUILTIN,
            instructions: "Their steps",
            enabled: false,
            revision: 5,
        });
        renderControl();
        await openSkill("geo-basics");

        await userEvent.click(screen.getByLabelText("Enable geo-basics"));

        await waitFor(() => expect(mockUpdateSkill).toHaveBeenCalledTimes(1));
        expect(screen.getByText(/revision 3/)).toBeInTheDocument();
    });

    it("a built-in offers Reset (confirmed first), not Delete", async () => {
        mockResetSkill.mockResolvedValue({
            ...BUILTIN,
            description: "Seeded trigger",
            is_modified: false,
            revision: 5,
        });
        renderControl();
        await openSkill("geo-basics");

        expect(
            screen.queryByRole("button", { name: /Delete/ }),
        ).not.toBeInTheDocument();
        await userEvent.click(
            screen.getByRole("button", { name: /Reset to default/ }),
        );
        expect(mockResetSkill).not.toHaveBeenCalled();
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm reset" }),
        );

        await waitFor(() =>
            expect(mockResetSkill).toHaveBeenCalledWith("geo-basics", {
                expected_revision: 3,
            }),
        );
        expect(await screen.findByLabelText("Description")).toHaveValue(
            "Seeded trigger",
        );
    });

    it("disables Reset for an unmodified built-in", async () => {
        mockListSkills.mockResolvedValue([{ ...BUILTIN, is_modified: false }]);
        renderControl();
        await openSkill("geo-basics");

        expect(
            screen.getByRole("button", { name: /Reset to default/ }),
        ).toBeDisabled();
    });

    it("a custom skill offers Delete (confirmed first), not Reset", async () => {
        mockDeleteSkill.mockResolvedValue(undefined);
        renderControl();
        await openSkill("my-skill");

        expect(
            screen.queryByRole("button", { name: /Reset to default/ }),
        ).not.toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
        await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(mockDeleteSkill).not.toHaveBeenCalled();

        await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm delete" }),
        );
        await waitFor(() =>
            expect(mockDeleteSkill).toHaveBeenCalledWith("my-skill"),
        );
        await waitFor(() =>
            expect(
                screen.queryByLabelText("Instructions"),
            ).not.toBeInTheDocument(),
        );
    });

    it("collapses the editor when the row is clicked again", async () => {
        renderControl();
        await openSkill("my-skill");
        expect(screen.getByLabelText("Instructions")).toBeInTheDocument();
        await openSkill("my-skill");
        expect(screen.queryByLabelText("Instructions")).not.toBeInTheDocument();
    });
});

describe("SkillsControl — new skill", () => {
    it("disables Create until a name is entered", async () => {
        renderControl();
        await screen.findByText("geo-basics");
        await userEvent.click(screen.getByRole("button", { name: /New skill/ }));

        const form = screen.getByText("New custom skill").parentElement!;
        const create = within(form).getByRole("button", { name: "Create" });
        expect(create).toBeDisabled();
        await userEvent.type(within(form).getByLabelText("Name"), "x");
        expect(create).toBeEnabled();
    });

    it("creates a custom skill and opens it", async () => {
        const created = {
            ...CUSTOM,
            name: "new-one",
            description: "Trigger",
            instructions: "Body",
            sdk_scopes: ["ml"],
            lead_only: true,
        };
        mockCreateSkill.mockResolvedValue(created);
        mockListSkills
            .mockResolvedValueOnce([BUILTIN, CUSTOM])
            .mockResolvedValue([BUILTIN, CUSTOM, created]);
        renderControl();
        await screen.findByText("geo-basics");
        await userEvent.click(screen.getByRole("button", { name: /New skill/ }));

        const form = screen.getByText("New custom skill").parentElement!;
        await userEvent.type(within(form).getByLabelText("Name"), "new-one");
        await userEvent.type(within(form).getByLabelText("Description"), "Trigger");
        await userEvent.type(within(form).getByLabelText("Instructions"), "Body");
        await userEvent.type(within(form).getByLabelText("SDK scopes"), "ml");
        await userEvent.click(within(form).getByLabelText("Lead only"));
        await userEvent.click(within(form).getByRole("button", { name: "Create" }));

        await waitFor(() =>
            expect(mockCreateSkill).toHaveBeenCalledWith({
                name: "new-one",
                description: "Trigger",
                instructions: "Body",
                sdk_scopes: ["ml"],
                lead_only: true,
            }),
        );
        expect(
            await screen.findByLabelText("Instructions"),
        ).toHaveValue("Body");
        expect(screen.queryByText("New custom skill")).not.toBeInTheDocument();
    });

    it("shows a name clash inline and can be cancelled", async () => {
        mockCreateSkill.mockRejectedValue(
            new ApiError("Skill 'my-skill' already exists", 409),
        );
        renderControl();
        await screen.findByText("geo-basics");
        await userEvent.click(screen.getByRole("button", { name: /New skill/ }));

        const form = screen.getByText("New custom skill").parentElement!;
        await userEvent.type(within(form).getByLabelText("Name"), "my-skill");
        await userEvent.type(within(form).getByLabelText("Description"), "d");
        await userEvent.type(within(form).getByLabelText("Instructions"), "i");
        await userEvent.click(within(form).getByRole("button", { name: "Create" }));

        expect(
            await screen.findByText("Skill 'my-skill' already exists"),
        ).toBeInTheDocument();
        await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
        expect(screen.queryByText("New custom skill")).not.toBeInTheDocument();
    });
});

/**
 * SystemPromptControl contract
 * (components/agent-context/system-prompt-control.tsx)
 *
 * The chat agent's base prompt template as a viewport, gated on
 * `can('platform:admin')`.
 *
 *  - The shipped prompt (revision 0) renders unbadged, with no Reset.
 *  - Saving PUTs the template with the revision the editor opened with.
 *  - A 409 stale revision shows the "changed by someone else" note and never
 *    re-fires the PUT; Reload adopts their version.
 *  - A 422 (the template cannot render) is shown inline with its message.
 *  - An override shows Modified and offers Reset (two-step), which POSTs the
 *    editor's revision and restores the shipped prompt.
 *
 * Boundaries mocked: the entmoot client and the auth session. The hooks and
 * react-query are real, so capability-to-request wiring is exercised.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@fangorn/core";

const mockGetSystemPrompt = jest.fn();
const mockUpdateSystemPrompt = jest.fn();
const mockResetSystemPrompt = jest.fn();

jest.mock("@fangorn/react", () => ({
    useFangorn: () => ({
        entmoot: {
            getSystemPrompt: (...args: unknown[]) => mockGetSystemPrompt(...args),
            updateSystemPrompt: (...args: unknown[]) =>
                mockUpdateSystemPrompt(...args),
            resetSystemPrompt: (...args: unknown[]) =>
                mockResetSystemPrompt(...args),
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

import { SystemPromptControlViewport } from "@/components/agent-context/system-prompt-control";

const SHIPPED = {
    agent_id: "chat",
    template: "You are Fangorn. Today is {{ current_date }}.",
    is_modified: false,
    shipped_template: "You are Fangorn. Today is {{ current_date }}.",
    shipped_template_changed: false,
    revision: 0,
    updated_by: null,
    updated_at: null,
};
const OVERRIDE = {
    ...SHIPPED,
    template: "Be brief.",
    is_modified: true,
    revision: 2,
    updated_by: "duncan",
    updated_at: "2026-10-02T09:00:00Z",
};

const CONFLICT = new ApiError(
    JSON.stringify({
        message: "stale revision",
        expected_revision: 0,
        current_revision: 1,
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
            <SystemPromptControlViewport id="v" />
        </QueryClientProvider>,
    );
}

async function editTemplate(text: string) {
    const editor = await screen.findByLabelText("Template");
    await userEvent.clear(editor);
    await userEvent.type(editor, text);
}

beforeEach(() => {
    jest.clearAllMocks();
    mockRole = "admin";
    mockGetSystemPrompt.mockResolvedValue(SHIPPED);
});

describe("SystemPromptControl — gate", () => {
    it("fails closed for a non-admin and never fetches", () => {
        mockRole = "user";
        renderControl();

        expect(
            screen.getByText("Platform administrator capability required."),
        ).toBeInTheDocument();
        expect(mockGetSystemPrompt).not.toHaveBeenCalled();
    });

    it("shows a load failure inline", async () => {
        mockGetSystemPrompt.mockRejectedValue(new ApiError("unavailable", 503));
        renderControl();

        expect(await screen.findByRole("alert")).toHaveTextContent(
            "unavailable",
        );
    });
});

describe("SystemPromptControl — shipped prompt", () => {
    it("renders the template unbadged, with the variables explained and no Reset", async () => {
        renderControl();

        expect(await screen.findByLabelText("Template")).toHaveValue(
            SHIPPED.template,
        );
        expect(screen.getByText(/revision 0/)).toBeInTheDocument();
        expect(screen.getByText("{{ current_date }}")).toBeInTheDocument();
        expect(screen.getByText("{{ current_year }}")).toBeInTheDocument();
        expect(screen.queryByText("Modified")).not.toBeInTheDocument();
        expect(
            screen.queryByRole("button", { name: /Reset to default/ }),
        ).not.toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    });

    it("Save PUTs the template with the opened revision and adopts the result", async () => {
        mockUpdateSystemPrompt.mockResolvedValue({
            ...OVERRIDE,
            template: "Short.",
            revision: 1,
        });
        renderControl();
        await editTemplate("Short.");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        await waitFor(() =>
            expect(mockUpdateSystemPrompt).toHaveBeenCalledWith({
                expected_revision: 0,
                template: "Short.",
            }),
        );
        expect(await screen.findByText("Modified")).toBeInTheDocument();
        expect(screen.getByText(/revision 1/)).toBeInTheDocument();
    });

    it("Discard restores the opened template", async () => {
        renderControl();
        await editTemplate("Scratch");
        await userEvent.click(screen.getByRole("button", { name: "Discard" }));

        expect(screen.getByLabelText("Template")).toHaveValue(SHIPPED.template);
    });

    it("a 409 shows the conflict note, never retries, and Reload adopts their version", async () => {
        mockUpdateSystemPrompt.mockRejectedValue(CONFLICT);
        renderControl();
        await editTemplate("Mine");
        mockGetSystemPrompt.mockResolvedValue({ ...OVERRIDE, revision: 1 });
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(
            await screen.findByText(/Changed by someone else/),
        ).toBeInTheDocument();
        expect(mockUpdateSystemPrompt).toHaveBeenCalledTimes(1);
        expect(screen.getByLabelText("Template")).toHaveValue("Mine");
        await waitFor(() => expect(mockGetSystemPrompt).toHaveBeenCalledTimes(2));

        await userEvent.click(screen.getByRole("button", { name: "Reload" }));

        expect(screen.getByLabelText("Template")).toHaveValue(OVERRIDE.template);
        expect(screen.getByText(/revision 1/)).toBeInTheDocument();
        expect(
            screen.queryByText(/Changed by someone else/),
        ).not.toBeInTheDocument();
    });

    it("a 422 shows the render error inline", async () => {
        mockUpdateSystemPrompt.mockRejectedValue(
            new ApiError("'nope' is undefined", 422),
        );
        renderControl();
        await editTemplate("Hi {{ nope }}");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(await screen.findByRole("alert")).toHaveTextContent(
            "'nope' is undefined",
        );
    });
});

describe("SystemPromptControl — override", () => {
    beforeEach(() => {
        mockGetSystemPrompt.mockResolvedValue(OVERRIDE);
    });

    it("an override saved against the current shipped prompt is not flagged", async () => {
        renderControl();
        expect(await screen.findByText("Modified")).toBeInTheDocument();
        expect(
            screen.queryByText(/shipped prompt has changed/),
        ).not.toBeInTheDocument();
    });

    it("shows the shipped template read-only without touching the override", async () => {
        renderControl();
        expect(await screen.findByLabelText("Template")).toHaveValue(
            OVERRIDE.template,
        );
        expect(screen.queryByLabelText("Shipped template")).not.toBeInTheDocument();

        await userEvent.click(
            screen.getByRole("button", { name: "View shipped prompt" }),
        );

        const shipped = screen.getByLabelText("Shipped template");
        expect(shipped).toHaveValue(SHIPPED.template);
        expect(shipped).toHaveAttribute("readonly");
        expect(screen.getByLabelText("Template")).toHaveValue(OVERRIDE.template);
        expect(mockResetSystemPrompt).not.toHaveBeenCalled();
        expect(mockUpdateSystemPrompt).not.toHaveBeenCalled();
    });

    it("points the stale-override banner at the read-only view, not Reset", async () => {
        mockGetSystemPrompt.mockResolvedValue({
            ...OVERRIDE,
            shipped_template_changed: true,
        });
        renderControl();
        const banner = await screen.findByText(/shipped prompt has changed/);
        expect(banner).toHaveTextContent("View shipped prompt");
        expect(banner).not.toHaveTextContent("Reset");
    });

    it("flags an override the shipped prompt has moved on from", async () => {
        mockGetSystemPrompt.mockResolvedValue({
            ...OVERRIDE,
            shipped_template_changed: true,
        });
        renderControl();
        expect(
            await screen.findByText(/shipped prompt has changed/),
        ).toBeInTheDocument();
    });

    it("shows Modified and resets (confirmed first) with the opened revision", async () => {
        mockResetSystemPrompt.mockResolvedValue(SHIPPED);
        renderControl();

        expect(await screen.findByText("Modified")).toBeInTheDocument();
        await userEvent.click(
            screen.getByRole("button", { name: /Reset to default/ }),
        );
        expect(mockResetSystemPrompt).not.toHaveBeenCalled();
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm reset" }),
        );

        await waitFor(() =>
            expect(mockResetSystemPrompt).toHaveBeenCalledWith({
                expected_revision: 2,
            }),
        );
        expect(await screen.findByLabelText("Template")).toHaveValue(
            SHIPPED.template,
        );
        expect(screen.queryByText("Modified")).not.toBeInTheDocument();
        expect(
            screen.queryByRole("button", { name: /Reset to default/ }),
        ).not.toBeInTheDocument();
    });

    it("a reset 409 shows the conflict note with Reload", async () => {
        mockResetSystemPrompt.mockRejectedValue(CONFLICT);
        renderControl();
        await userEvent.click(
            await screen.findByRole("button", { name: /Reset to default/ }),
        );
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm reset" }),
        );

        expect(
            await screen.findByText(/Changed by someone else/),
        ).toBeInTheDocument();
        expect(mockResetSystemPrompt).toHaveBeenCalledTimes(1);
        expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
    });
});

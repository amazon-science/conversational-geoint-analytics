/**
 * ContextControl contract (components/agent-context/context-control.tsx)
 *
 * The platform's always-on context blocks as a viewport, gated on
 * `can('platform:admin')`.
 *
 *  - The list renders blocks in the order the server gives (prompt order),
 *    each with its position, title and an enabled toggle, under a one-line
 *    explainer that enabled blocks join every chat agent's system prompt.
 *  - Toggling PATCHes `enabled` with the row's `expected_revision`.
 *  - Saving PATCHes only changed fields — including `position`, the ordering
 *    control — with the revision the editor was seeded from.
 *  - A 409 shows the conflict note and never retries; a 422 budget refusal
 *    shows the server's message inline.
 *  - Delete is two-step. New block defaults its position after the last one.
 *
 * Boundaries mocked: the entmoot client and the auth session.
 */

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@fangorn/core";

const mockListContextBlocks = jest.fn();
const mockCreateContextBlock = jest.fn();
const mockUpdateContextBlock = jest.fn();
const mockDeleteContextBlock = jest.fn();

jest.mock("@fangorn/react", () => ({
    useFangorn: () => ({
        entmoot: {
            listContextBlocks: (...args: unknown[]) =>
                mockListContextBlocks(...args),
            createContextBlock: (...args: unknown[]) =>
                mockCreateContextBlock(...args),
            updateContextBlock: (...args: unknown[]) =>
                mockUpdateContextBlock(...args),
            deleteContextBlock: (...args: unknown[]) =>
                mockDeleteContextBlock(...args),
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

import { ContextControlViewport } from "@/components/agent-context/context-control";

const TONE = {
    id: "b-1",
    title: "Tone",
    body: "Be brief.",
    position: 0,
    enabled: true,
    revision: 2,
    updated_by: "mike",
    created_at: "2026-10-01T09:00:00Z",
    updated_at: "2026-10-02T09:00:00Z",
};
const UNITS = {
    ...TONE,
    id: "b-2",
    title: "Units",
    body: "Use metres.",
    position: 4,
    enabled: false,
    revision: 1,
    updated_by: null,
};

function renderControl() {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false, gcTime: 0 },
            mutations: { retry: false },
        },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <ContextControlViewport id="v" />
        </QueryClientProvider>,
    );
}

beforeEach(() => {
    jest.clearAllMocks();
    mockRole = "admin";
    mockListContextBlocks.mockResolvedValue([TONE, UNITS]);
});

describe("ContextControl — gate", () => {
    it("fails closed for a non-admin and never fetches", () => {
        mockRole = "user";
        renderControl();

        expect(
            screen.getByText("Platform administrator capability required."),
        ).toBeInTheDocument();
        expect(mockListContextBlocks).not.toHaveBeenCalled();
    });
});

describe("ContextControl — list", () => {
    it("renders blocks in prompt order with the explainer", async () => {
        renderControl();

        await screen.findByText("Tone");
        expect(
            screen.getByText(/added to every chat agent's system prompt/),
        ).toBeInTheDocument();
        const titles = screen
            .getAllByText(/^(Tone|Units)$/)
            .map((el) => el.textContent);
        expect(titles).toEqual(["Tone", "Units"]);
        expect(screen.getByLabelText("Enable Tone")).toBeChecked();
        expect(screen.getByLabelText("Enable Units")).not.toBeChecked();
    });

    it("says so when there are no blocks", async () => {
        mockListContextBlocks.mockResolvedValue([]);
        renderControl();
        expect(await screen.findByText("No context blocks.")).toBeInTheDocument();
    });

    it("toggle PATCHes enabled with the row's expected revision", async () => {
        mockUpdateContextBlock.mockResolvedValue({ ...UNITS, enabled: true });
        renderControl();

        await userEvent.click(await screen.findByLabelText("Enable Units"));

        await waitFor(() =>
            expect(mockUpdateContextBlock).toHaveBeenCalledWith("b-2", {
                expected_revision: 1,
                enabled: true,
            }),
        );
    });

    it("a toggle 422 shows the budget message", async () => {
        mockUpdateContextBlock.mockRejectedValue(
            new ApiError("Enabled context exceeds 8000 characters", 422),
        );
        renderControl();

        await userEvent.click(await screen.findByLabelText("Enable Units"));

        expect(
            await screen.findByText("Enabled context exceeds 8000 characters"),
        ).toBeInTheDocument();
    });
});

describe("ContextControl — editor", () => {
    it("saves changed title, body and position with the seeded revision", async () => {
        mockUpdateContextBlock.mockResolvedValue({
            ...TONE,
            title: "Voice",
            body: "Be brief. Be kind.",
            position: 7,
            revision: 3,
        });
        renderControl();
        await userEvent.click(await screen.findByText("Tone"));

        const title = screen.getByLabelText("Title");
        await userEvent.clear(title);
        await userEvent.type(title, "Voice");
        await userEvent.type(screen.getByLabelText("Body"), " Be kind.");
        const position = screen.getByLabelText("Position");
        await userEvent.clear(position);
        await userEvent.type(position, "7");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        await waitFor(() =>
            expect(mockUpdateContextBlock).toHaveBeenCalledWith("b-1", {
                expected_revision: 2,
                title: "Voice",
                body: "Be brief. Be kind.",
                position: 7,
            }),
        );
        expect(await screen.findByText(/revision 3/)).toBeInTheDocument();
    });

    it("an own toggle rebases the open editor and keeps the draft", async () => {
        const toggled = { ...TONE, enabled: false, revision: 3 };
        mockUpdateContextBlock
            .mockResolvedValueOnce(toggled)
            .mockResolvedValueOnce({ ...toggled, body: "Be brief!", revision: 4 });
        mockListContextBlocks
            .mockResolvedValueOnce([TONE, UNITS])
            .mockResolvedValue([toggled, UNITS]);
        renderControl();
        await userEvent.click(await screen.findByText("Tone"));

        await userEvent.type(screen.getByLabelText("Body"), "!");
        await userEvent.click(screen.getByLabelText("Enable Tone"));
        expect(await screen.findByText(/revision 3/)).toBeInTheDocument();
        expect(screen.getByLabelText("Body")).toHaveValue("Be brief.!");

        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        await waitFor(() =>
            expect(mockUpdateContextBlock).toHaveBeenLastCalledWith("b-1", {
                expected_revision: 3,
                body: "Be brief.!",
            }),
        );
        expect(
            screen.queryByText(/Changed by someone else/),
        ).not.toBeInTheDocument();
    });

    it("treats an emptied position as no change and can discard a draft", async () => {
        renderControl();
        await userEvent.click(await screen.findByText("Tone"));

        const save = screen.getByRole("button", { name: "Save" });
        await userEvent.clear(screen.getByLabelText("Position"));
        expect(save).toBeDisabled();

        await userEvent.clear(screen.getByLabelText("Title"));
        expect(save).toBeEnabled();
        await userEvent.click(screen.getByRole("button", { name: "Discard" }));
        expect(screen.getByLabelText("Title")).toHaveValue("Tone");
        expect(screen.getByLabelText("Position")).toHaveValue(0);
        expect(save).toBeDisabled();
    });

    it("a 409 shows the conflict note, never retries, and Reload adopts theirs", async () => {
        mockUpdateContextBlock.mockRejectedValue(
            new ApiError(
                JSON.stringify({
                    message: "stale",
                    expected_revision: 2,
                    current_revision: 3,
                }),
                409,
            ),
        );
        const theirs = { ...TONE, body: "Their body", revision: 3 };
        mockListContextBlocks
            .mockResolvedValueOnce([TONE, UNITS])
            .mockResolvedValue([theirs, UNITS]);
        renderControl();
        await userEvent.click(await screen.findByText("Tone"));

        await userEvent.type(screen.getByLabelText("Body"), "!");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(
            await screen.findByText(/Changed by someone else/),
        ).toBeInTheDocument();
        expect(mockUpdateContextBlock).toHaveBeenCalledTimes(1);
        await waitFor(() =>
            expect(mockListContextBlocks).toHaveBeenCalledTimes(2),
        );

        await userEvent.click(screen.getByRole("button", { name: "Reload" }));
        expect(screen.getByLabelText("Body")).toHaveValue("Their body");
    });

    it("renders a Pydantic validation list as readable text", async () => {
        mockUpdateContextBlock.mockRejectedValue(
            new ApiError(
                JSON.stringify([
                    { loc: ["body", "title"], msg: "String too long" },
                    { loc: ["body", "body"], msg: "Field required" },
                ]),
                422,
            ),
        );
        renderControl();
        await userEvent.click(await screen.findByText("Tone"));

        await userEvent.type(screen.getByLabelText("Body"), "!");
        await userEvent.click(screen.getByRole("button", { name: "Save" }));

        expect(
            await screen.findByText("String too long; Field required"),
        ).toBeInTheDocument();
    });

    it("shows Deleting... while the DELETE is in flight", async () => {
        mockDeleteContextBlock.mockReturnValue(new Promise(() => {}));
        renderControl();
        await userEvent.click(await screen.findByText("Units"));

        await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm delete" }),
        );

        expect(
            await screen.findByRole("button", { name: /Deleting\.\.\./ }),
        ).toBeDisabled();
    });

    it("deletes only after confirmation", async () => {
        mockDeleteContextBlock.mockResolvedValue(undefined);
        renderControl();
        await userEvent.click(await screen.findByText("Units"));

        await userEvent.click(screen.getByRole("button", { name: /Delete/ }));
        expect(mockDeleteContextBlock).not.toHaveBeenCalled();
        await userEvent.click(
            screen.getByRole("button", { name: "Confirm delete" }),
        );

        await waitFor(() =>
            expect(mockDeleteContextBlock).toHaveBeenCalledWith("b-2"),
        );
        await waitFor(() =>
            expect(screen.queryByLabelText("Body")).not.toBeInTheDocument(),
        );
    });
});

describe("ContextControl — new block", () => {
    it("defaults the position after the last block and creates it", async () => {
        const created = { ...TONE, id: "b-3", title: "Safety", body: "Cite.", position: 5 };
        mockCreateContextBlock.mockResolvedValue(created);
        mockListContextBlocks
            .mockResolvedValueOnce([TONE, UNITS])
            .mockResolvedValue([TONE, UNITS, created]);
        renderControl();
        await screen.findByText("Tone");
        await userEvent.click(screen.getByRole("button", { name: /New block/ }));

        const form = screen.getByText("New context block").parentElement!;
        expect(within(form).getByLabelText("Position")).toHaveValue(5);
        expect(within(form).getByRole("button", { name: "Create" })).toBeDisabled();
        await userEvent.type(within(form).getByLabelText("Title"), "Safety");
        await userEvent.type(within(form).getByLabelText("Body"), "Cite.");
        await userEvent.click(within(form).getByRole("button", { name: "Create" }));

        await waitFor(() =>
            expect(mockCreateContextBlock).toHaveBeenCalledWith({
                title: "Safety",
                body: "Cite.",
                position: 5,
            }),
        );
        expect(await screen.findByLabelText("Body")).toHaveValue("Cite.");
        expect(screen.queryByText("New context block")).not.toBeInTheDocument();
    });

    it("starts at position 0 with no blocks, shows a 422, and cancels", async () => {
        mockListContextBlocks.mockResolvedValue([]);
        mockCreateContextBlock.mockRejectedValue(
            new ApiError("Enabled context exceeds 8000 characters", 422),
        );
        renderControl();
        await screen.findByText("No context blocks.");
        await userEvent.click(screen.getByRole("button", { name: /New block/ }));

        const form = screen.getByText("New context block").parentElement!;
        expect(within(form).getByLabelText("Position")).toHaveValue(0);
        await userEvent.type(within(form).getByLabelText("Title"), "Big");
        await userEvent.type(within(form).getByLabelText("Body"), "x");
        await userEvent.click(within(form).getByRole("button", { name: "Create" }));

        expect(
            await screen.findByText("Enabled context exceeds 8000 characters"),
        ).toBeInTheDocument();
        await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
        expect(screen.queryByText("New context block")).not.toBeInTheDocument();
    });
});

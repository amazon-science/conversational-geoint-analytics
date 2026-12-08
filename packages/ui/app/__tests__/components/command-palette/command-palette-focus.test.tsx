/**
 * Focus contract for the command palette (components/command-palette):
 *
 * - Opening the palette remembers the control that had focus.
 * - Closing it with Escape, by clicking away, or by running a command hands
 *   focus back to that control (the command may then move focus itself).
 * - Closing never steals focus from a control the user has since moved to.
 */

import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";
import {
    OperatorRegistry,
    PluginRegistryContext,
    type Operator,
} from "@fangorn/plugins";

import {
    CommandPalette,
    closeCommandPalette,
    openCommandPalette,
    toggleCommandPalette,
} from "@/components/command-palette/command-palette";

jest.mock("@fangorn/react", () => ({
    useFangorn: () => ({}),
}));

const mockInvoke = jest.fn();

const operator: Operator = {
    id: "test.op",
    label: "Do the thing",
    category: "Test",
    execute: jest.fn(),
};

const operators = new OperatorRegistry();
operators.register(operator);

// The palette runs commands through registry.ops (the provider's path).
const registry = { operators, ops: { invoke: mockInvoke } };

function renderPalette() {
    return render(
        <PluginRegistryContext.Provider value={registry as never}>
            <button type="button">Trigger</button>
            <button type="button">Elsewhere</button>
            <CommandPalette />
        </PluginRegistryContext.Provider>,
    );
}

async function openFrom(trigger: HTMLElement) {
    trigger.focus();
    act(() => openCommandPalette());
    const input = screen.getByPlaceholderText("Type a command...");
    await waitFor(() => expect(input).toHaveFocus());
    return input;
}

beforeEach(() => {
    mockInvoke.mockReset().mockResolvedValue({ status: "ok" });
});

afterEach(() => {
    act(() => closeCommandPalette());
});

describe("CommandPalette focus return", () => {
    it("returns focus to the previous control on Escape", async () => {
        const user = userEvent.setup();
        renderPalette();
        const trigger = screen.getByRole("button", { name: "Trigger" });

        await openFrom(trigger);
        await user.keyboard("{Escape}");

        expect(screen.queryByPlaceholderText("Type a command...")).toBeNull();
        expect(document.activeElement).toBe(trigger);
    });

    it("returns focus to the previous control when toggled closed", async () => {
        renderPalette();
        const trigger = screen.getByRole("button", { name: "Trigger" });

        await openFrom(trigger);
        act(() => toggleCommandPalette());

        expect(screen.queryByPlaceholderText("Type a command...")).toBeNull();
        expect(document.activeElement).toBe(trigger);
    });

    it("returns focus to the previous control on click-away", async () => {
        const user = userEvent.setup();
        renderPalette();
        const trigger = screen.getByRole("button", { name: "Trigger" });

        const input = await openFrom(trigger);
        const overlay = input.closest("[data-command-palette]") as HTMLElement;
        await user.click(overlay);

        expect(screen.queryByPlaceholderText("Type a command...")).toBeNull();
        expect(document.activeElement).toBe(trigger);
    });

    it("returns focus to the previous control after running a command", async () => {
        const user = userEvent.setup();
        renderPalette();
        const trigger = screen.getByRole("button", { name: "Trigger" });

        await openFrom(trigger);
        await user.keyboard("{Enter}");

        expect(mockInvoke).toHaveBeenCalledWith("test.op", undefined);
        expect(screen.queryByPlaceholderText("Type a command...")).toBeNull();
        expect(document.activeElement).toBe(trigger);
    });

    it("does not steal focus from a control the user moved to", async () => {
        renderPalette();
        const trigger = screen.getByRole("button", { name: "Trigger" });
        const elsewhere = screen.getByRole("button", { name: "Elsewhere" });

        await openFrom(trigger);
        elsewhere.focus();
        act(() => closeCommandPalette());

        expect(document.activeElement).toBe(elsewhere);
    });
});

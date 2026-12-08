/**
 * Contract for components/command-palette/command-palette.tsx
 *
 * 1. Rendered order, keyboard highlight and Enter all use ONE list:
 *    - no query: commands grouped by category (category headers shown);
 *    - with a query: ranked, exact label first, even when that crosses
 *      category groups (no headers).
 * 2. A command whose palette entry prompts opens its prompt: the palette
 *    lists the prompt's choices, and choosing one invokes the operator with
 *    `toParams(choice)`. A command without a prompt runs at once with its
 *    `palette.params(ctx)` (or no params).
 * 3. Commands are not listed when `palette: false`, when `poll` fails, when
 *    `palette.params` returns null, or when a prompt has no choices.
 * 4. A KeyBadge is shown only for a shortcut the app binds (not for a
 *    prompting command).
 * 5. With the real core operators, Send Message is not listed.
 * 6. Commands run through `registry.ops.invoke` (the provider's path, which
 *    notifies operatorExecuted listeners), not `operators.invoke`.
 *
 * Boundaries: FangornClient is a stub. The plugin runtime and stores are
 * real.
 */

import React from "react";
import { render, screen, act, fireEvent, within } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));

import {
    OperatorRegistry,
    PluginRegistryContext,
    type Operator,
    type PluginRegistry,
} from "@fangorn/plugins";
import { FangornContext } from "@fangorn/react";
import type { FangornClient } from "@fangorn/core";
import {
    CommandPalette,
    openCommandPalette,
    closeCommandPalette,
} from "@/components/command-palette/command-palette";
import { coreOperators } from "@/lib/plugins/core-operators";
import { buildOperatorContext } from "@/lib/plugins/operator-context";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const client = {
    entmoot: { createChat: jest.fn() },
} as unknown as FangornClient;

function op(
    id: string,
    label: string,
    category: string,
    extra: Partial<Operator> = {},
): Operator {
    return {
        id,
        label,
        category,
        execute: jest.fn().mockResolvedValue({ status: "ok" }),
        ...extra,
    };
}

/** The provider's ops.invoke, stubbed: builds the shared context and runs. */
const opsInvoke = jest.fn();

function renderPalette(ops: Operator[]) {
    const operators = new OperatorRegistry();
    operators.registerAll(ops);
    opsInvoke.mockReset();
    opsInvoke.mockImplementation((id: string, params?: unknown) =>
        operators.invoke(id, buildOperatorContext(client), params),
    );
    const registry = {
        operators,
        ops: { invoke: opsInvoke },
    } as unknown as PluginRegistry;
    render(
        <FangornContext.Provider value={client}>
            <PluginRegistryContext.Provider value={registry}>
                <CommandPalette />
            </PluginRegistryContext.Provider>
        </FangornContext.Provider>,
    );
    act(() => openCommandPalette());
    return operators;
}

function input(): HTMLInputElement {
    return screen.getByRole("textbox") as HTMLInputElement;
}

function rows(): HTMLElement[] {
    return screen.queryAllByRole("option");
}

function renderedIds(): string[] {
    return rows().map((r) => r.getAttribute("data-operator-id") ?? "");
}

function selectedId(): string | null {
    return (
        rows()
            .find((r) => r.getAttribute("aria-selected") === "true")
            ?.getAttribute("data-operator-id") ?? null
    );
}

function type(text: string) {
    fireEvent.change(input(), { target: { value: text } });
}

function press(key: string) {
    fireEvent.keyDown(input(), { key });
}

afterEach(() => {
    act(() => closeCommandPalette());
});

// ---------------------------------------------------------------------------
// Order and ranking
// ---------------------------------------------------------------------------

describe("ranking", () => {
    it("renders the exact label match first and Enter runs it", async () => {
        const partial = op("t.partial", "Probe Extended", "test");
        const exact = op("t.exact", "Probe", "test");
        renderPalette([partial, exact]);

        type("Probe");

        expect(renderedIds()).toEqual(["t.exact", "t.partial"]);
        expect(selectedId()).toBe("t.exact");
        await act(async () => press("Enter"));
        expect(exact.execute).toHaveBeenCalledTimes(1);
        expect(partial.execute).not.toHaveBeenCalled();
        // Through registry.ops, the path plugins use (operatorExecuted).
        expect(opsInvoke).toHaveBeenCalledWith("t.exact", undefined);
    });

    it("shows the empty state for a nonsense query", () => {
        renderPalette([op("t.a", "Alpha", "test")]);
        type("qqqzzzxxx");
        expect(rows()).toHaveLength(0);
        expect(screen.getByText("No matching commands")).toBeInTheDocument();
    });
});

describe("rendered, highlighted and invoked order agree", () => {
    // Registration (and category) order: alpha, alpha, beta. Ranked for
    // "zeta": beta's exact match first, which grouping would put last.
    const build = () => [
        op("a.one", "Zeta Tool", "alpha"),
        op("a.two", "Zeta Other", "alpha"),
        op("b.one", "Zeta", "beta"),
    ];

    it("with a query, follows the ranking across categories", async () => {
        const ops = build();
        renderPalette(ops);
        type("zeta");

        expect(renderedIds()).toEqual(["b.one", "a.one", "a.two"]);
        expect(selectedId()).toBe("b.one");

        press("ArrowDown");
        expect(selectedId()).toBe("a.one");
        press("ArrowDown");
        expect(selectedId()).toBe("a.two");
        press("ArrowDown"); // clamps at the end
        expect(selectedId()).toBe("a.two");
        press("ArrowUp");
        expect(selectedId()).toBe("a.one");

        await act(async () => press("Enter"));
        expect(ops[0].execute).toHaveBeenCalledTimes(1);
        expect(ops[1].execute).not.toHaveBeenCalled();
        expect(ops[2].execute).not.toHaveBeenCalled();
    });

    it("with no query, groups by category and keyboard crosses groups", async () => {
        const ops = [
            op("a.one", "Alpha One", "alpha"),
            op("b.one", "Beta One", "beta"),
            op("a.two", "Alpha Two", "alpha"),
        ];
        renderPalette(ops);

        expect(renderedIds()).toEqual(["a.one", "a.two", "b.one"]);
        expect(screen.getByText("alpha", { selector: "div" })).toBeInTheDocument();
        expect(screen.getByText("beta", { selector: "div" })).toBeInTheDocument();

        press("ArrowDown");
        press("ArrowDown");
        expect(selectedId()).toBe("b.one");
        await act(async () => press("Enter"));
        expect(ops[1].execute).toHaveBeenCalledTimes(1);
        expect(ops[0].execute).not.toHaveBeenCalled();
        expect(ops[2].execute).not.toHaveBeenCalled();
    });

    it("clicking a row runs that row", async () => {
        const ops = build();
        renderPalette(ops);
        type("zeta");
        await act(async () => {
            fireEvent.click(rows()[2]);
        });
        expect(ops[1].execute).toHaveBeenCalledTimes(1);
    });
});

// ---------------------------------------------------------------------------
// Inputs: prompt, params, or hidden
// ---------------------------------------------------------------------------

describe("inputs", () => {
    it("prompts for a choice, then runs with the chosen params", async () => {
        const pick = op("t.pick", "Pick Colour", "test", {
            palette: {
                prompt: {
                    placeholder: "Choose a colour...",
                    choices: () => [
                        { value: "r", label: "Red" },
                        { value: "g", label: "Green" },
                    ],
                    toParams: (value) => ({ colour: value }),
                },
            },
        });
        renderPalette([pick]);

        await act(async () => press("Enter"));
        expect(pick.execute).not.toHaveBeenCalled();
        expect(input()).toHaveAttribute("placeholder", "Choose a colour...");
        expect(rows().map((r) => r.textContent)).toEqual(["Red", "Green"]);

        type("gre");
        expect(rows().map((r) => r.textContent)).toEqual(["Green"]);
        await act(async () => press("Enter"));

        expect(pick.execute).toHaveBeenCalledWith(expect.anything(), {
            colour: "g",
        });
        expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    });

    it("runs a direct command with its palette params", async () => {
        const direct = op("t.direct", "Direct", "test", {
            palette: { params: () => ({ id: "v1" }) },
        });
        renderPalette([direct]);
        await act(async () => press("Enter"));
        expect(direct.execute).toHaveBeenCalledWith(expect.anything(), {
            id: "v1",
        });
    });

    it("does not list commands it cannot supply inputs for", () => {
        renderPalette([
            op("t.shown", "Shown", "test"),
            op("t.optout", "Opted Out", "test", { palette: false }),
            op("t.poll", "Unavailable", "test", { poll: () => false }),
            op("t.noparams", "No Params", "test", {
                palette: { params: () => null },
            }),
            op("t.nochoices", "No Choices", "test", {
                palette: {
                    prompt: {
                        placeholder: "",
                        choices: () => [],
                        toParams: () => ({}),
                    },
                },
            }),
        ]);
        expect(renderedIds()).toEqual(["t.shown"]);
    });

    it("lists a command registered after the palette mounted", () => {
        const operators = renderPalette([op("t.a", "Alpha", "test")]);
        act(() => operators.register(op("t.b", "Beta", "test")));
        expect(renderedIds()).toEqual(["t.a", "t.b"]);
    });
});

// ---------------------------------------------------------------------------
// Shortcut badges
// ---------------------------------------------------------------------------

describe("shortcut badges", () => {
    it("shows a bound shortcut and hides a prompting command's", () => {
        renderPalette([
            op("t.bound", "Bound", "test", { shortcut: "mod+alt+n" }),
            op("t.prompt", "Prompted", "test", {
                shortcut: "mod+alt+p",
                palette: {
                    prompt: {
                        placeholder: "",
                        choices: () => [{ value: "x", label: "X" }],
                        toParams: () => ({}),
                    },
                },
            }),
        ]);
        const [bound, prompted] = rows();
        expect(within(bound).getAllByText(/^(Ctrl|Alt|N|⌘|⌥)$/)).toHaveLength(3);
        expect(prompted.querySelector("kbd")).toBeNull();
    });
});

// ---------------------------------------------------------------------------
// Core operators
// ---------------------------------------------------------------------------

describe("with the core operators", () => {
    it("does not list Send Message", () => {
        renderPalette(coreOperators);
        expect(renderedIds()).not.toContain("fangorn.chat.send");
        type("Send Message");
        expect(rows()).toHaveLength(0);
    });

    it("lists only commands marked listable", () => {
        renderPalette(coreOperators);
        const hidden = coreOperators
            .filter((o) => o.palette === false)
            .map((o) => o.id);
        for (const id of renderedIds()) {
            expect(hidden).not.toContain(id);
        }
    });
});

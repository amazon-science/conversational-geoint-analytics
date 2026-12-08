/**
 * Contract: every shortcut the command palette shows is bound.
 *
 * useKeyboardShortcuts binds each registered operator's shortcut (via
 * `boundShortcut`, which drops a prompting command's shortcut, the same
 * rule the palette's KeyBadge uses). Escape's fixed binding is "Clear
 * Selection"'s shortcut.
 *
 * SHORTCUT_EFFECTS has one row per core operator with a bound shortcut; a
 * new shortcut without a row fails. Each row presses the real key against
 * the real core operators and asserts the command's effect.
 *
 * Shortcuts run through `registry.ops.invoke` (the provider's path, which
 * notifies operatorExecuted listeners), not `operators.invoke`.
 *
 * Also: `matchesShortcut` matches modifiers exactly and letter keys by
 * physical key (macOS Option rewrites `e.key`); an operator shortcut does
 * not fire from a text field unless it has a modifier, nor ever under AltGr
 * (Windows reports AltGr as Ctrl+Alt, so AltGr+N would look like
 * mod+alt+n while the user types "ń"); with no registry in
 * context (unit renders) nothing operator-bound fires.
 *
 * Boundaries: FangornClient is a stub. Stores and the operator registry
 * are real.
 */

import React from "react";
import { renderHook, act } from "@testing-library/react";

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
    useKeyboardShortcuts,
    matchesShortcut,
} from "@/hooks/use-keyboard-shortcuts";
import { coreOperators } from "@/lib/plugins/core-operators";
import { boundShortcut } from "@/lib/plugins/palette-commands";
import { buildOperatorContext } from "@/lib/plugins/operator-context";
import { useViewportStore, findNode } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import { useMessageStore } from "@/lib/store/message/message-slice";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const createChat = jest.fn();
const client = { entmoot: { createChat } } as unknown as FangornClient;

/** The provider's ops.invoke, stubbed: builds the shared context and runs. */
const opsInvoke = jest.fn();

function renderShortcuts(ops: Operator[] = coreOperators) {
    const operators = new OperatorRegistry();
    operators.registerAll(ops);
    opsInvoke.mockImplementation((id: string, params?: unknown) =>
        operators.invoke(id, buildOperatorContext(client), params),
    );
    const registry = {
        operators,
        ops: { invoke: opsInvoke },
    } as unknown as PluginRegistry;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
        <FangornContext.Provider value={client}>
            <PluginRegistryContext.Provider value={registry}>
                {children}
            </PluginRegistryContext.Provider>
        </FangornContext.Provider>
    );
    return renderHook(() => useKeyboardShortcuts(), { wrapper });
}

/** Dispatch the keydown a user makes for `shortcut` (Linux/Windows form). */
function pressShortcut(shortcut: string, target: EventTarget = window) {
    const parts = shortcut.split("+");
    const key = parts[parts.length - 1];
    const mods = new Set(parts.slice(0, -1));
    const keyName = key === "escape" ? "Escape" : key;
    const event = new KeyboardEvent("keydown", {
        key: keyName,
        code: /^[a-z]$/.test(key) ? `Key${key.toUpperCase()}` : keyName,
        ctrlKey: mods.has("mod"),
        shiftKey: mods.has("shift"),
        altKey: mods.has("alt"),
        bubbles: true,
        cancelable: true,
    });
    target.dispatchEvent(event);
    return event;
}

const flush = () => act(async () => {});

/** Effect of each bound core shortcut, from a known start. */
const SHORTCUT_EFFECTS: Record<
    string,
    { arrange: () => void; assert: () => void }
> = {
    "fangorn.selection.clear": {
        arrange: () => useSelectionStore.getState().setSelection(["f1"]),
        assert: () =>
            expect(useSelectionStore.getState().selectedFeatureIds).toEqual([]),
    },
    "fangorn.chat.create": {
        arrange: () => {
            useWorkspaceStore.setState({
                activeWorkspace: { id: "ws-1", name: "W" } as never,
            });
        },
        // Opens the draft chat; the first send creates the session.
        assert: () => {
            expect(createChat).not.toHaveBeenCalled();
            const pane = findNode(useViewportStore.getState().layout, "v1");
            expect(pane?.type === "viewport" && pane.state?.chatId).toBe("new");
        },
    },
};

let now = 100_000;
let dateNowSpy: jest.SpyInstance;

beforeEach(() => {
    jest.clearAllMocks();
    now += 1_000;
    dateNowSpy = jest.spyOn(Date, "now").mockImplementation(() => now);
    useViewportStore.setState({
        layout: { type: "viewport", id: "v1", viewport: "chat" },
        activeViewportId: null,
        floatingViewport: null,
    });
    useSelectionStore.getState().reset();
    useWorkspaceStore.setState({ activeWorkspace: null });
    useMessageStore.setState({ chats: [] });
});

afterEach(() => {
    dateNowSpy.mockRestore();
});

// ---------------------------------------------------------------------------
// Every shown shortcut is bound
// ---------------------------------------------------------------------------

describe("core operator shortcuts", () => {
    const bound = coreOperators.filter((o) => boundShortcut(o));

    it("has an effect row for exactly the operators with a bound shortcut", () => {
        expect(bound.map((o) => o.id).sort()).toEqual(
            Object.keys(SHORTCUT_EFFECTS).sort(),
        );
    });

    it.each(bound.map((o) => [o.id, boundShortcut(o) as string]))(
        "%s (%s) runs from the keyboard",
        async (id, shortcut) => {
            const { unmount } = renderShortcuts();
            SHORTCUT_EFFECTS[id].arrange();

            const event = pressShortcut(shortcut);
            await flush();

            expect(event.defaultPrevented || shortcut === "escape").toBe(true);
            SHORTCUT_EFFECTS[id].assert();
            unmount();
        },
    );

    it("New Chat does not take browser-reserved Ctrl+N", () => {
        const newChat = coreOperators.find((o) => o.id === "fangorn.chat.create");
        expect(boundShortcut(newChat as Operator)).not.toBe("mod+n");
    });
});

// ---------------------------------------------------------------------------
// Binding rules
// ---------------------------------------------------------------------------

describe("operator shortcut binding", () => {
    function probe(shortcut: string, extra: Partial<Operator> = {}): Operator {
        return {
            id: "t.probe",
            label: "Probe",
            category: "test",
            shortcut,
            execute: jest.fn().mockResolvedValue({ status: "ok" }),
            ...extra,
        };
    }

    it("runs through registry.ops, the path plugins use", async () => {
        const op = probe("mod+alt+j");
        const { unmount } = renderShortcuts([op]);
        pressShortcut("mod+alt+j");
        await flush();
        expect(opsInvoke).toHaveBeenCalledWith("t.probe", undefined);
        expect(op.execute).toHaveBeenCalledTimes(1);
        unmount();
    });

    it("does not fire an unmodified shortcut from a text field", async () => {
        const op = probe("g");
        const { unmount } = renderShortcuts([op]);
        const field = document.createElement("input");
        document.body.appendChild(field);

        pressShortcut("g", field);
        await flush();
        expect(op.execute).not.toHaveBeenCalled();

        now += 1_000; // past the repeat throttle
        pressShortcut("g");
        await flush();
        expect(op.execute).toHaveBeenCalledTimes(1);

        field.remove();
        unmount();
    });

    it("fires a modified shortcut from a text field", async () => {
        const op = probe("mod+alt+j");
        const { unmount } = renderShortcuts([op]);
        const field = document.createElement("textarea");
        document.body.appendChild(field);

        pressShortcut("mod+alt+j", field);
        await flush();
        expect(op.execute).toHaveBeenCalledTimes(1);

        field.remove();
        unmount();
    });

    it("does not fire under AltGr, which Windows reports as Ctrl+Alt", async () => {
        const op = probe("mod+alt+n");
        const { unmount } = renderShortcuts([op]);
        const field = document.createElement("textarea");
        document.body.appendChild(field);

        const altGrN = new KeyboardEvent("keydown", {
            key: "ń",
            code: "KeyN",
            ctrlKey: true,
            altKey: true,
            modifierAltGraph: true,
            bubbles: true,
            cancelable: true,
        } as KeyboardEventInit);
        expect(altGrN.getModifierState("AltGraph")).toBe(true);
        field.dispatchEvent(altGrN);
        await flush();

        expect(op.execute).not.toHaveBeenCalled();
        expect(altGrN.defaultPrevented).toBe(false);

        // Real Ctrl+Alt+N (no AltGr) still runs it.
        now += 1_000;
        pressShortcut("mod+alt+n", field);
        await flush();
        expect(op.execute).toHaveBeenCalledTimes(1);

        field.remove();
        unmount();
    });

    it("does not fire an unavailable operator", async () => {
        const op = probe("mod+alt+j", { poll: () => false });
        const { unmount } = renderShortcuts([op]);
        pressShortcut("mod+alt+j");
        await flush();
        expect(op.execute).not.toHaveBeenCalled();
        unmount();
    });

    it("does not bind a prompting operator's shortcut", async () => {
        const op = probe("mod+alt+j", {
            palette: {
                prompt: {
                    placeholder: "",
                    choices: () => [{ value: "x", label: "X" }],
                    toParams: () => ({}),
                },
            },
        });
        const { unmount } = renderShortcuts([op]);
        const event = pressShortcut("mod+alt+j");
        await flush();
        expect(op.execute).not.toHaveBeenCalled();
        expect(event.defaultPrevented).toBe(false);
        unmount();
    });

    it("binds nothing operator-based without a registry in context", async () => {
        const { unmount } = renderHook(() => useKeyboardShortcuts());
        useWorkspaceStore.setState({
            activeWorkspace: { id: "ws-1", name: "W" } as never,
        });
        const event = pressShortcut("mod+alt+n");
        await flush();
        expect(createChat).not.toHaveBeenCalled();
        expect(event.defaultPrevented).toBe(false);
        unmount();
    });
});

describe("matchesShortcut", () => {
    const key = (init: KeyboardEventInit) => new KeyboardEvent("keydown", init);

    it("treats mod as Ctrl or Cmd, and needs every modifier exactly", () => {
        expect(matchesShortcut(key({ key: "n", ctrlKey: true, altKey: true }), "mod+alt+n")).toBe(true);
        expect(matchesShortcut(key({ key: "n", metaKey: true, altKey: true }), "mod+alt+n")).toBe(true);
        expect(matchesShortcut(key({ key: "n", ctrlKey: true }), "mod+alt+n")).toBe(false);
        expect(
            matchesShortcut(key({ key: "N", ctrlKey: true, altKey: true, shiftKey: true }), "mod+alt+n"),
        ).toBe(false);
        expect(matchesShortcut(key({ key: "Escape" }), "escape")).toBe(true);
        expect(matchesShortcut(key({ key: "Escape", ctrlKey: true }), "escape")).toBe(false);
    });

    it("matches a letter by physical key when Option rewrites e.key", () => {
        expect(
            matchesShortcut(key({ key: "˜", code: "KeyN", metaKey: true, altKey: true }), "mod+alt+n"),
        ).toBe(true);
    });
});

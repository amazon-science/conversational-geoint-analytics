/**
 * Focus contract for ShareButton (components/header/share-button.tsx):
 *
 * - When the floating Members pane closes from inside the pane (its Close
 *   button) or from a global shortcut while focus is in the pane, focus
 *   returns to the Share button instead of being dropped on <body>.
 * - If the user has moved focus to another control, closing the pane leaves
 *   it there.
 */

import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

// The shared lucide-react manual mock lacks the Users icon; stub every icon.
jest.mock("lucide-react", () => {
    const ReactActual = jest.requireActual<typeof import("react")>("react");
    return new Proxy(
        {},
        {
            get: (_target, name: string) => {
                if (name === "__esModule") return true;
                const Icon = ReactActual.forwardRef<SVGSVGElement>(
                    (props, ref) =>
                        ReactActual.createElement("svg", { ref, ...props }),
                );
                Icon.displayName = `Lucide${name}`;
                return Icon;
            },
        },
    );
});

import { ShareButton } from "@/components/header/share-button";
import { useViewportStore } from "@/lib/store/viewport-slice";

const initialViewportState = useViewportStore.getState();

/** Stands in for FloatingViewport: a Close button while Members is open. */
function MembersPaneStub() {
    const floating = useViewportStore((s) => s.floatingViewport);
    const close = useViewportStore((s) => s.closeFloatingViewport);
    if (floating?.type !== "members") return null;
    return (
        <div>
            <button type="button" onClick={close}>
                Close pane
            </button>
        </div>
    );
}

function renderShare() {
    return render(
        <>
            <ShareButton />
            <button type="button">Elsewhere</button>
            <MembersPaneStub />
        </>,
    );
}

beforeEach(() => {
    useViewportStore.setState(initialViewportState, true);
});

describe("ShareButton focus return", () => {
    it("returns focus to Share when the pane's Close button closes it", async () => {
        const user = userEvent.setup();
        renderShare();
        const share = screen.getByTitle("Workspace members");

        await user.click(share);
        await user.click(screen.getByRole("button", { name: "Close pane" }));

        expect(useViewportStore.getState().floatingViewport).toBeNull();
        expect(document.activeElement).toBe(share);
    });

    it("returns focus to Share when a shortcut closes the pane", async () => {
        const user = userEvent.setup();
        renderShare();
        const share = screen.getByTitle("Workspace members");

        share.focus();
        await user.keyboard("{Enter}");
        screen.getByRole("button", { name: "Close pane" }).focus();
        // What the workspace Escape shortcut does.
        act(() => useViewportStore.getState().closeFloatingViewport());

        expect(screen.queryByRole("button", { name: "Close pane" })).toBeNull();
        expect(document.activeElement).toBe(share);
    });

    it("keeps focus on Share when Share itself closes the pane", async () => {
        const user = userEvent.setup();
        renderShare();
        const share = screen.getByTitle("Workspace members");

        share.focus();
        await user.keyboard("{Enter}");
        await user.keyboard("{Enter}");

        expect(useViewportStore.getState().floatingViewport).toBeNull();
        expect(document.activeElement).toBe(share);
    });

    it("does not steal focus from a control the user moved to", async () => {
        const user = userEvent.setup();
        renderShare();
        const elsewhere = screen.getByRole("button", { name: "Elsewhere" });

        await user.click(screen.getByTitle("Workspace members"));
        elsewhere.focus();
        act(() => useViewportStore.getState().closeFloatingViewport());

        expect(document.activeElement).toBe(elsewhere);
    });
});

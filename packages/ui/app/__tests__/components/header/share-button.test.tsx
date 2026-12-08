/**
 * Contract for components/header/share-button.tsx (ShareButton):
 *
 * - Renders a single button titled "Workspace members" (accessible name via
 *   the title attribute) containing a Users icon.
 * - Toggle behavior driven by the viewport store's floatingViewport state:
 *     - When no floating viewport is open (or one of a different type is
 *       open), clicking the button pops out the "members" floating viewport
 *       (floatingViewport.type becomes "members").
 *     - When the "members" floating viewport is already open, clicking the
 *       button closes it (floatingViewport becomes null).
 * - "Open" state is derived strictly from floatingViewport?.type ===
 *   "members" — a floating viewport of another type must NOT count as open,
 *   so clicking then replaces it with the members viewport rather than
 *   closing it.
 * - Visual affordance: the button is highlighted (solid text-white) when
 *   the members viewport is open, and uses the Home link's muted white (text-white/50) otherwise.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

// The shared lucide-react manual mock does not export the Users icon used by
// ShareButton, so provide it here (all icons resolved lazily via a Proxy).
jest.mock("lucide-react", () => {
    const ReactActual = jest.requireActual<typeof import("react")>("react");
    return new Proxy(
        {},
        {
            get: (_target, name: string) => {
                if (name === "__esModule") return true;
                const Icon = ReactActual.forwardRef<SVGSVGElement>(
                    (props, ref) =>
                        ReactActual.createElement("svg", {
                            ref,
                            "data-testid": `lucide-${name.toLowerCase()}`,
                            "aria-label": name,
                            ...props,
                        }),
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

beforeEach(() => {
    useViewportStore.setState(initialViewportState, true);
});

function getButton() {
    return screen.getByTitle("Workspace members");
}

describe("ShareButton", () => {
    it("renders a button titled 'Workspace members'", () => {
        render(<ShareButton />);
        const button = getButton();
        expect(button).toBeInTheDocument();
        expect(button.tagName).toBe("BUTTON");
    });

    it("opens the members floating viewport when none is open", async () => {
        const user = userEvent.setup();
        render(<ShareButton />);

        expect(useViewportStore.getState().floatingViewport).toBeNull();

        await user.click(getButton());

        expect(useViewportStore.getState().floatingViewport?.type).toBe(
            "members",
        );
    });

    it("closes the members floating viewport when it is already open", async () => {
        const user = userEvent.setup();
        render(<ShareButton />);

        await user.click(getButton());
        expect(useViewportStore.getState().floatingViewport?.type).toBe(
            "members",
        );

        await user.click(getButton());
        expect(useViewportStore.getState().floatingViewport).toBeNull();
    });

    it("replaces a floating viewport of a different type instead of closing it", async () => {
        const user = userEvent.setup();
        useViewportStore
            .getState()
            .popOutViewport("chat" as never, { some: "state" });
        render(<ShareButton />);

        await user.click(getButton());

        const floating = useViewportStore.getState().floatingViewport;
        expect(floating).not.toBeNull();
        expect(floating?.type).toBe("members");
    });

    it("highlights the button while the members viewport is open and not otherwise", async () => {
        const user = userEvent.setup();
        render(<ShareButton />);

        expect(getButton()).toHaveClass("text-white/50");
        expect(getButton()).not.toHaveClass("text-white");

        await user.click(getButton());
        expect(getButton()).toHaveClass("text-white");
        expect(getButton()).not.toHaveClass("text-white/50");

        await user.click(getButton());
        expect(getButton()).toHaveClass("text-white/50");
    });
});

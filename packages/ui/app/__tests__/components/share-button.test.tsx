/**
 * Contract of components/header/share-button.tsx (ShareButton):
 *
 * - Renders a single button titled "Workspace members".
 * - When no floating viewport is open (or a floating viewport of a
 *   different type is open), the button is in the "closed" state:
 *   clicking it pops out the "members" floating viewport
 *   (viewport store's floatingViewport becomes { type: "members", ... }).
 * - When the floating viewport of type "members" IS open, the button is
 *   in the "open" state (highlighted / solid white on the dark header): clicking it closes
 *   the floating viewport (floatingViewport becomes null).
 * - Toggling therefore alternates open <-> closed across clicks.
 */
import { render, screen } from "@testing-library/react";

// The global lucide-react mock doesn't include the Users icon; extend it
// per-file using the same pattern as other component tests.
jest.mock("lucide-react", () => {
  const R = require("react");
  const icon = (name: string) => {
    const Icon = R.forwardRef((props: Record<string, unknown>, ref: unknown) =>
      R.createElement("svg", { ref, "data-testid": `icon-${name}`, ...props }),
    );
    Icon.displayName = `Icon${name}`;
    return Icon;
  };
  return new Proxy({}, { get: (_t, prop: string) => icon(prop) });
});

import userEvent from "@testing-library/user-event";
import { ShareButton } from "@/components/header/share-button";
import { useViewportStore } from "@/lib/store/viewport-slice";

beforeEach(() => {
  useViewportStore.setState({ floatingViewport: null });
});

describe("ShareButton", () => {
  it("renders a button titled 'Workspace members'", () => {
    render(<ShareButton />);
    expect(
      screen.getByRole("button", { name: "Workspace members" }),
    ).toBeInTheDocument();
  });

  it("opens the members floating viewport when clicked while closed", async () => {
    const user = userEvent.setup();
    render(<ShareButton />);

    await user.click(screen.getByRole("button", { name: "Workspace members" }));

    expect(useViewportStore.getState().floatingViewport).toMatchObject({
      type: "members",
    });
  });

  it("closes the floating viewport when clicked while members panel is open", async () => {
    useViewportStore.setState({ floatingViewport: { type: "members" } });
    const user = userEvent.setup();
    render(<ShareButton />);

    await user.click(screen.getByRole("button", { name: "Workspace members" }));

    expect(useViewportStore.getState().floatingViewport).toBeNull();
  });

  it("opens members (does not close) when a different floating viewport is open", async () => {
    useViewportStore.setState({ floatingViewport: { type: "map" } });
    const user = userEvent.setup();
    render(<ShareButton />);

    await user.click(screen.getByRole("button", { name: "Workspace members" }));

    expect(useViewportStore.getState().floatingViewport).toMatchObject({
      type: "members",
    });
  });

  it("toggles open and closed across successive clicks", async () => {
    const user = userEvent.setup();
    render(<ShareButton />);
    const button = screen.getByRole("button", { name: "Workspace members" });

    await user.click(button);
    expect(useViewportStore.getState().floatingViewport).toMatchObject({
      type: "members",
    });

    await user.click(button);
    expect(useViewportStore.getState().floatingViewport).toBeNull();
  });

  it("reflects the open state visually when the members panel is open", () => {
    useViewportStore.setState({ floatingViewport: { type: "members" } });
    render(<ShareButton />);
    const button = screen.getByRole("button", { name: "Workspace members" });
    expect(button.className).toContain("text-white");
    expect(button.className).not.toContain("text-white/50");
  });

  it("reflects the closed state visually when nothing is open", () => {
    render(<ShareButton />);
    const button = screen.getByRole("button", { name: "Workspace members" });
    // Same muted white as the Home link: the header is dark in both themes,
    // so a theme text token would vanish in light mode.
    expect(button.className).toContain("text-white/50");
  });
});

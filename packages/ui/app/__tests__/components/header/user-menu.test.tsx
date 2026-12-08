/**
 * Contract of UserMenu (components/header/user-menu.tsx):
 *
 * - Renders an avatar trigger button whose fallback text is the user's
 *   initials:
 *     * name present  -> first letter of each space-separated word,
 *       uppercased, at most 2 characters ("Jane Doe" -> "JD",
 *       "Ann Bee Cee" -> "AB", "plato" -> "P");
 *     * no name, email present -> first character of email, uppercased;
 *     * neither -> "U".
 * - Clicking the trigger opens a dropdown menu that shows:
 *     * the user's name and email when present (each line omitted when the
 *       corresponding field is absent);
 *     * a theme toggle and a layout-density toggle button labelled
 *       "Spaced" when density is "spaced" and "Compact" otherwise;
 *     * a "Platform admin" link to /admin ONLY when the user's role is
 *       "admin" — cosmetic, since /admin's layout and Xylem both re-check;
 *     * a "Sign out" item.
 * - Clicking the density button flips the UI store's layoutDensity between
 *   "spaced" and "compressed" (reading current value from the store at
 *   click time), which also persists to localStorage and sets the
 *   data-density attribute on <html> (via the store's setLayoutDensity).
 * - Selecting "Sign out" invokes logout() from the auth hook and the menu
 *   closes.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import "@testing-library/jest-dom";

import { UserMenu } from "@/components/header/user-menu";
import { useUIStore } from "@/lib/store/ui-slice";

// --- Boundary mocks ---

// The shared lucide-react mock does not export every icon this tree needs
// (LogOut, Maximize2, Minimize2, ...); extend it with an on-demand Proxy.
jest.mock("lucide-react", () => {
  const actual = jest.requireActual("lucide-react");
  const ReactLib = jest.requireActual("react");
  const make = (name: string) => {
    const Icon = ReactLib.forwardRef(
      (props: Record<string, unknown>, ref: React.Ref<SVGSVGElement>) =>
        ReactLib.createElement("svg", {
          ref,
          "data-testid": `lucide-${name.toLowerCase()}`,
          ...props,
        }),
    );
    Icon.displayName = `Lucide${name}`;
    return Icon;
  };
  const cache: Record<string, unknown> = {};
  return new Proxy(actual, {
    get(target, prop: string) {
      if (prop in target) return target[prop];
      if (typeof prop === "string" && /^[A-Z]/.test(prop)) {
        cache[prop] = cache[prop] ?? make(prop);
        return cache[prop];
      }
      return undefined;
    },
  });
});

// Auth boundary (network/session). useUserProfile reads the same hook, so
// `role` here is what drives the admin entry.
let mockUser: { name?: string; email?: string; role?: string } | null = null;
const mockLogout = jest.fn();
jest.mock("@/hooks/auth", () => ({
  useAuth: () => ({
    user: mockUser,
    isAuthenticated: !!mockUser,
    isLoading: false,
    logout: mockLogout,
  }),
}));

// next-themes (third-party theme provider boundary used by ThemeToggle)
const mockSetTheme = jest.fn();
jest.mock("next-themes", () => ({
  useTheme: () => ({ setTheme: mockSetTheme, resolvedTheme: "light" }),
}));

async function openMenu(user: ReturnType<typeof userEvent.setup>) {
  // The trigger is the only button rendered before the menu opens.
  await user.click(screen.getByRole("button"));
  await screen.findByRole("menu");
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { name: "Jane Doe", email: "jane@example.com" };
  localStorage.clear();
  document.documentElement.removeAttribute("data-density");
  useUIStore.setState({ layoutDensity: "spaced" });
});

describe("UserMenu avatar initials", () => {
  it("shows two initials from a multi-word name", () => {
    mockUser = { name: "Jane Doe" };
    render(<UserMenu />);
    expect(screen.getByRole("button")).toHaveTextContent(/^JD$/);
  });

  it("caps initials at two characters for long names", () => {
    mockUser = { name: "Ann Bee Cee" };
    render(<UserMenu />);
    expect(screen.getByRole("button")).toHaveTextContent(/^AB$/);
  });

  it("uppercases a single-word name to one initial", () => {
    mockUser = { name: "plato" };
    render(<UserMenu />);
    expect(screen.getByRole("button")).toHaveTextContent(/^P$/);
  });

  it("falls back to the first letter of the email when name is absent", () => {
    mockUser = { email: "zed@example.com" };
    render(<UserMenu />);
    expect(screen.getByRole("button")).toHaveTextContent(/^Z$/);
  });

  it('falls back to "U" when there is no user at all', () => {
    mockUser = null;
    render(<UserMenu />);
    expect(screen.getByRole("button")).toHaveTextContent(/^U$/);
  });
});

describe("UserMenu dropdown content", () => {
  it("shows the user's name and email in the menu label", async () => {
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    expect(screen.getByText("Jane Doe")).toBeInTheDocument();
    expect(screen.getByText("jane@example.com")).toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: /sign out/i }),
    ).toBeInTheDocument();
  });

  it("omits the name and email lines when the user has neither", async () => {
    mockUser = null;
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    expect(screen.queryByText("Jane Doe")).not.toBeInTheDocument();
    expect(screen.queryByText("jane@example.com")).not.toBeInTheDocument();
    // The menu itself still opens with the sign-out entry.
    expect(
      screen.getByRole("menuitem", { name: /sign out/i }),
    ).toBeInTheDocument();
  });
});

describe("UserMenu platform-admin entry", () => {
  it("links an admin to /admin", async () => {
    mockUser = { name: "Jane Doe", email: "jane@example.com", role: "admin" };
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    expect(
      screen.getByRole("menuitem", { name: /platform admin/i }),
    ).toBeInTheDocument();
    // Reached via the label rather than the menuitem element: `asChild` makes
    // the anchor *be* the menuitem in a browser, but the mocked Radix slot
    // wraps it instead. closest("a") holds either way.
    expect(screen.getByText("Platform admin").closest("a")).toHaveAttribute(
      "href",
      "/admin",
    );
  });

  it("omits the entry for a non-admin", async () => {
    mockUser = { name: "Jane Doe", email: "jane@example.com", role: "user" };
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    expect(
      screen.queryByRole("menuitem", { name: /platform admin/i }),
    ).not.toBeInTheDocument();
    // The rest of the menu is unaffected.
    expect(
      screen.getByRole("menuitem", { name: /sign out/i }),
    ).toBeInTheDocument();
  });

  it("omits the entry when the user carries no role at all", async () => {
    mockUser = { name: "Jane Doe" };
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    expect(
      screen.queryByRole("menuitem", { name: /platform admin/i }),
    ).not.toBeInTheDocument();
  });
});

describe("UserMenu layout density toggle", () => {
  it('labels the toggle "Spaced" when density is spaced and flips the store to compressed on click', async () => {
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    const densityButton = screen.getByRole("menuitem", { name: /spaced/i });
    expect(
      screen.queryByRole("menuitem", { name: /compact/i }),
    ).not.toBeInTheDocument();

    await user.click(densityButton);

    expect(useUIStore.getState().layoutDensity).toBe("compressed");
    expect(localStorage.getItem("layoutDensity")).toBe("compressed");
    expect(document.documentElement.getAttribute("data-density")).toBe(
      "compressed",
    );
  });

  it('labels the toggle "Compact" when density is compressed and flips back to spaced on click', async () => {
    useUIStore.setState({ layoutDensity: "compressed" });
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    const densityButton = screen.getByRole("menuitem", { name: /compact/i });
    await user.click(densityButton);

    expect(useUIStore.getState().layoutDensity).toBe("spaced");
    expect(localStorage.getItem("layoutDensity")).toBe("spaced");
  });

  it("toggles based on the store value at click time (two clicks round-trip)", async () => {
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    // First click: spaced -> compressed. The menu stays open (plain button,
    // not a menu item), so we can click again.
    await user.click(screen.getByRole("menuitem", { name: /spaced|compact/i }));
    expect(useUIStore.getState().layoutDensity).toBe("compressed");

    await user.click(screen.getByRole("menuitem", { name: /spaced|compact/i }));
    expect(useUIStore.getState().layoutDensity).toBe("spaced");
  });
});

describe("UserMenu sign out", () => {
  it("invokes logout and closes the menu when Sign out is selected", async () => {
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    await user.click(screen.getByRole("menuitem", { name: /sign out/i }));

    expect(mockLogout).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.queryByRole("menu")).not.toBeInTheDocument(),
    );
  });
});

describe("UserMenu theme item", () => {
  // Arrow-key reachability needs real Radix focus handling, which jsdom does
  // not reproduce; it is covered in tests/e2e/a11y-keyboard.spec.ts.
  it("is a menu item that switches the theme and keeps the menu open", async () => {
    const user = userEvent.setup();
    render(<UserMenu />);
    await openMenu(user);

    await user.click(screen.getByRole("menuitem", { name: /light|dark/i }));

    expect(mockSetTheme).toHaveBeenCalledWith("dark");
    expect(screen.getByRole("menu")).toBeInTheDocument();
  });
});

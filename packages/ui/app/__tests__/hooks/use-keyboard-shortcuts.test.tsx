/**
 * Contract of hooks/use-keyboard-shortcuts.ts (useKeyboardShortcuts):
 *
 * Registers a global window "keydown" listener (removed on unmount) that:
 * - Cmd/Ctrl+K: prevents default and toggles the command palette.
 * - Cmd/Ctrl+\: prevents default; closes the floating viewport if one is
 *   open, otherwise pops out the "chat" viewport.
 * - Cmd/Ctrl+Shift+D: prevents default and toggles the "dark" class on
 *   document.documentElement.
 * - Escape (when focus is NOT in an input/textarea/contentEditable):
 *   closes the floating viewport if one is open, otherwise clears the
 *   current selection. Escape inside an input does nothing.
 * - Identical shortcuts repeated within 100ms are throttled (covered in
 *   detail by use-keyboard-shortcuts-throttle.test.tsx).
 * - Keys with no binding fall through without preventing default or
 *   touching any store.
 */
import { renderHook } from "@testing-library/react";
import { useKeyboardShortcuts } from "@/hooks/use-keyboard-shortcuts";

jest.mock("@/components/command-palette/command-palette", () => ({
  toggleCommandPalette: jest.fn(),
}));

// ---- Stateful store fakes (zustand boundary) ----
type FloatingViewport = { type: string } | null;

const viewportState: {
  floatingViewport: FloatingViewport;
  closeFloatingViewport: jest.Mock;
  popOutViewport: jest.Mock;
} = {
  floatingViewport: null,
  closeFloatingViewport: jest.fn(() => {
    viewportState.floatingViewport = null;
  }),
  popOutViewport: jest.fn((type: string) => {
    viewportState.floatingViewport = { type };
  }),
};

const clearSelection = jest.fn();

jest.mock("@/lib/store", () => ({
  useViewportStore: { getState: () => viewportState },
}));

jest.mock("@/lib/store/selection-slice", () => ({
  useSelectionStore: { getState: () => ({ clearSelection }) },
}));

const { toggleCommandPalette } = jest.requireMock(
  "@/components/command-palette/command-palette",
) as { toggleCommandPalette: jest.Mock };

function pressKey(
  key: string,
  opts: { meta?: boolean; ctrl?: boolean; shift?: boolean } = {},
  target: EventTarget = window,
): KeyboardEvent {
  const event = new KeyboardEvent("keydown", {
    key,
    metaKey: !!opts.meta,
    ctrlKey: !!opts.ctrl,
    shiftKey: !!opts.shift,
    bubbles: true,
    cancelable: true,
  });
  target.dispatchEvent(event);
  return event;
}

// The hook throttles repeat shortcuts within 100ms; advance a fake clock
// between presses so consecutive presses in one test are not swallowed.
let now = 0;
let dateNowSpy: jest.SpyInstance;
const advance = (ms: number) => {
  now += ms;
};

beforeEach(() => {
  jest.clearAllMocks();
  now = 100_000;
  dateNowSpy = jest.spyOn(Date, "now").mockImplementation(() => now);
  viewportState.floatingViewport = null;
  document.documentElement.classList.remove("dark");
});

afterEach(() => {
  dateNowSpy.mockRestore();
});

describe("useKeyboardShortcuts", () => {
  it("Cmd+K toggles the command palette and prevents the browser default", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const event = pressKey("k", { meta: true });

    expect(toggleCommandPalette).toHaveBeenCalledTimes(1);
    expect(event.defaultPrevented).toBe(true);
    unmount();
  });

  it("Ctrl+K works as the non-Mac equivalent", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const event = pressKey("k", { ctrl: true });

    expect(toggleCommandPalette).toHaveBeenCalledTimes(1);
    expect(event.defaultPrevented).toBe(true);
    unmount();
  });

  it("plain 'k' without a modifier does nothing", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const event = pressKey("k");

    expect(toggleCommandPalette).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(false);
    unmount();
  });

  it("Cmd+\\ pops out the chat viewport when none is floating, and closes it when one is", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const openEvent = pressKey("\\", { meta: true });
    expect(viewportState.popOutViewport).toHaveBeenCalledWith("chat");
    expect(viewportState.floatingViewport).toEqual({ type: "chat" });
    expect(openEvent.defaultPrevented).toBe(true);

    advance(150);

    pressKey("\\", { meta: true });
    expect(viewportState.closeFloatingViewport).toHaveBeenCalledTimes(1);
    expect(viewportState.floatingViewport).toBeNull();
    // Pop-out must not have fired a second time on the close press.
    expect(viewportState.popOutViewport).toHaveBeenCalledTimes(1);
    unmount();
  });

  it("Cmd+Shift+D toggles dark mode on the document element", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const event = pressKey("D", { meta: true, shift: true });
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(event.defaultPrevented).toBe(true);

    advance(150);

    pressKey("D", { meta: true, shift: true });
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    unmount();
  });

  it("Escape clears the selection when no floating viewport is open", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    pressKey("Escape");

    expect(clearSelection).toHaveBeenCalledTimes(1);
    expect(viewportState.closeFloatingViewport).not.toHaveBeenCalled();
    unmount();
  });

  it("Escape closes the floating viewport instead of clearing the selection", () => {
    viewportState.floatingViewport = { type: "chat" };
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    pressKey("Escape");

    expect(viewportState.closeFloatingViewport).toHaveBeenCalledTimes(1);
    expect(viewportState.floatingViewport).toBeNull();
    expect(clearSelection).not.toHaveBeenCalled();
    unmount();
  });

  it("Escape inside an input or textarea is ignored", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const input = document.createElement("input");
    document.body.appendChild(input);
    pressKey("Escape", {}, input);

    advance(150);

    const textarea = document.createElement("textarea");
    document.body.appendChild(textarea);
    pressKey("Escape", {}, textarea);

    expect(clearSelection).not.toHaveBeenCalled();
    expect(viewportState.closeFloatingViewport).not.toHaveBeenCalled();

    input.remove();
    textarea.remove();
    unmount();
  });

  it("unbound keys fall through without preventing default", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    const event = pressKey("x", { meta: true });

    expect(event.defaultPrevented).toBe(false);
    expect(toggleCommandPalette).not.toHaveBeenCalled();
    expect(clearSelection).not.toHaveBeenCalled();
    unmount();
  });

  it("stops handling shortcuts after unmount", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());
    unmount();

    pressKey("k", { meta: true });

    expect(toggleCommandPalette).not.toHaveBeenCalled();
  });
});

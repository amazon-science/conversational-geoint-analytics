import { renderHook } from "@testing-library/react";
import { useKeyboardShortcuts } from "@/hooks/use-keyboard-shortcuts";

const mockPush = jest.fn();

jest.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }),
}));

jest.mock("@/components/command-palette/command-palette", () => ({
  toggleCommandPalette: jest.fn(),
}));

jest.mock("@/lib/store/selection-slice", () => ({
  useSelectionStore: {
    getState: () => ({ clearSelection: jest.fn() }),
  },
}));

jest.mock("@/lib/store", () => ({
  useViewportStore: {
    getState: () => ({
      floatingViewport: null,
      closeFloatingViewport: jest.fn(),
      popOutViewport: jest.fn(),
    }),
  },
}));

describe("useKeyboardShortcuts throttle", () => {
  let toggleCommandPalette: jest.Mock;
  let dateNowSpy: jest.SpyInstance;
  let currentTime = 0;

  beforeAll(() => {
    const commandPalette = require("@/components/command-palette/command-palette");
    toggleCommandPalette = commandPalette.toggleCommandPalette;
  });

  beforeEach(() => {
    jest.clearAllMocks();
    currentTime = 1000;
    dateNowSpy = jest.spyOn(Date, "now").mockImplementation(() => currentTime);
  });

  afterEach(() => {
    dateNowSpy.mockRestore();
  });

  it("throttles rapid keydown events within 100ms", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
      }),
    );

    expect(toggleCommandPalette).toHaveBeenCalledTimes(1);

    currentTime += 50;

    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
      }),
    );

    expect(toggleCommandPalette).toHaveBeenCalledTimes(1);

    unmount();
  });

  it("allows different shortcuts within 100ms", () => {
    const selectionStore = require("@/lib/store/selection-slice").useSelectionStore;
    const clearSelection = jest.fn();
    selectionStore.getState = () => ({ clearSelection });

    const { unmount } = renderHook(() => useKeyboardShortcuts());

    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
      }),
    );

    expect(toggleCommandPalette).toHaveBeenCalledTimes(1);

    currentTime += 50;

    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Escape",
        bubbles: true,
      }),
    );

    expect(clearSelection).toHaveBeenCalledTimes(1);

    unmount();
  });

  it("allows keydown events after 100ms", () => {
    const { unmount } = renderHook(() => useKeyboardShortcuts());

    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
      }),
    );

    expect(toggleCommandPalette).toHaveBeenCalledTimes(1);

    currentTime += 101;

    window.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "k",
        metaKey: true,
        bubbles: true,
      }),
    );

    expect(toggleCommandPalette).toHaveBeenCalledTimes(2);

    unmount();
  });
});

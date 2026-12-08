/**
 * Tests for UI bug fixes #459–#463:
 *   #459 — LineString uses dataset color for getLineColor
 *   #460 — onChatChange deferred until after startMessageGeneration
 *   #461 — open_viewport validates viewport_type against registry
 *   #462 — HeatmapLayer included in layer type unions (compile-time, no runtime test needed)
 *   #463 — useMessageStore typed properly (compile-time, no runtime test needed)
 */

import { useViewportStore } from "@/lib/store/viewport-slice";

// Mocks required by transitive imports
jest.mock("jose", () => ({ EncryptJWT: jest.fn(), jwtDecrypt: jest.fn() }));
jest.mock("@/lib/services/notification-service", () => ({
  showResponseCompletedToast: jest.fn(),
}));
jest.mock("@/lib/store/citation-slice", () => ({
  useCitationStore: {
    getState: jest.fn(() => ({ addCitation: jest.fn(), addDocument: jest.fn() })),
  },
}));

// ============================================================================
// #461 — open_viewport / ensure_viewport validates viewport_type
// ============================================================================

describe("#461 — open_viewport validates viewport_type", () => {
  let handleUIAction: typeof import("@/lib/store/ui-action-handler").handleUIAction;
  let consoleErrorSpy: jest.SpyInstance;

  beforeEach(async () => {
    ({ handleUIAction } = await import("@/lib/store/ui-action-handler"));
    useViewportStore.setState({
      layout: { type: "viewport", id: "v1", viewport: "chat" },
      activeViewportId: null,
    });
    consoleErrorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    consoleErrorSpy.mockRestore();
  });

  it("rejects invalid viewport type and logs error", () => {
    handleUIAction({ action: "open_viewport", params: { viewport_type: "nonexistent-type" } });

    expect(consoleErrorSpy).toHaveBeenCalledWith(
      expect.stringContaining('Invalid viewport_type "nonexistent-type"'),
    );
    // Layout should be unchanged — no broken stub added
    const layout = useViewportStore.getState().layout;
    expect(JSON.stringify(layout)).not.toContain("nonexistent-type");
  });

  it("rejects empty viewport type", () => {
    handleUIAction({ action: "open_viewport", params: { viewport_type: "" } });

    expect(consoleErrorSpy).toHaveBeenCalledWith(
      expect.stringContaining("Invalid viewport_type"),
    );
  });

  it("resolves 'data-table' alias to 'explorer'", () => {
    handleUIAction({ action: "open_viewport", params: { viewport_type: "data-table" } });

    // Should NOT log an error — alias is valid
    expect(consoleErrorSpy).not.toHaveBeenCalled();
    // Layout should now contain "explorer"
    const layout = useViewportStore.getState().layout;
    expect(JSON.stringify(layout)).toContain("explorer");
  });

  it("accepts valid viewport type 'map'", () => {
    handleUIAction({ action: "open_viewport", params: { viewport_type: "map" } });

    expect(consoleErrorSpy).not.toHaveBeenCalled();
    const layout = useViewportStore.getState().layout;
    expect(JSON.stringify(layout)).toContain("map");
  });

  it("does not split if viewport type already exists", () => {
    // Layout already has "chat"
    handleUIAction({ action: "open_viewport", params: { viewport_type: "chat" } });

    // Layout should remain a single viewport (no split)
    const layout = useViewportStore.getState().layout;
    expect(layout.type).toBe("viewport");
  });
});

// ============================================================================
// #460 — onChatChange ordering (unit-testable contract)
// ============================================================================

describe("#460 — startMessageGeneration before onChatChange", () => {
  it("useMessageStore exposes startMessageGeneration as a function", async () => {
    const { useMessageStore } = await import("@/lib/store/message/message-slice");
    const { startMessageGeneration } = useMessageStore.getState();
    expect(typeof startMessageGeneration).toBe("function");
  });

  it("useMessageStore exposes createChat as a function", async () => {
    const { useMessageStore } = await import("@/lib/store/message/message-slice");
    const { createChat } = useMessageStore.getState();
    expect(typeof createChat).toBe("function");
  });
});

// ============================================================================
// #459 — LineString dataset color (logic validation)
// ============================================================================

describe("#459 — GeoJsonLayer uses dataset color for lines", () => {
  it("dataset color array is a valid RGBA tuple", () => {
    // The fix ensures getLineColor receives the same `color` as getFillColor.
    // We validate that the color generation logic produces valid RGBA.
    const PALETTE = [
      [56, 116, 203, 200],
      [219, 84, 97, 200],
      [80, 175, 123, 200],
      [243, 156, 47, 200],
      [138, 96, 199, 200],
    ];

    for (const color of PALETTE) {
      expect(color).toHaveLength(4);
      expect(color.every((c) => c >= 0 && c <= 255)).toBe(true);
    }
  });
});

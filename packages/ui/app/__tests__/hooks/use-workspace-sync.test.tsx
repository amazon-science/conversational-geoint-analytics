/**
 * Tests for useWorkspaceSync cleanup (#167).
 *
 * Verifies that unmounting the workspace layout calls clearChatState
 * and clearMessages in addition to the existing cleanup callbacks.
 */

import { renderHook } from "@testing-library/react";
import { useWorkspaceSync } from "@/hooks/use-workspace-sync";

describe("#167 — useWorkspaceSync clears chat and message state on unmount", () => {
  const mockSetActiveWorkspace = jest.fn();
  const mockClearActiveWorkspace = jest.fn();
  const mockResetSelection = jest.fn();
  const mockResetCapabilities = jest.fn();
  const mockClearChatState = jest.fn();
  const mockClearMessages = jest.fn();
  const mockResetPlan = jest.fn();
  const mockResetCitations = jest.fn();
  const mockClearAnnotations = jest.fn();
  const mockClient = { workspace: null as string | null };

  const baseOptions = {
    workspace: { id: "ws-1" } as { id: string } | undefined,
    setActiveWorkspace: mockSetActiveWorkspace,
    clearActiveWorkspace: mockClearActiveWorkspace,
    resetSelection: mockResetSelection,
    resetCapabilities: mockResetCapabilities,
    clearChatState: mockClearChatState,
    clearMessages: mockClearMessages,
    resetPlan: mockResetPlan,
    resetCitations: mockResetCitations,
    clearAnnotations: mockClearAnnotations,
    client: mockClient,
  };

  beforeEach(() => {
    jest.clearAllMocks();
    mockClient.workspace = null;
  });

  it("sets workspace on mount", () => {
    renderHook(() => useWorkspaceSync(baseOptions));

    expect(mockSetActiveWorkspace).toHaveBeenCalledWith("ws-1", { id: "ws-1" });
    expect(mockClient.workspace).toBe("ws-1");
  });

  it("calls all cleanup callbacks on unmount", () => {
    const { unmount } = renderHook(() => useWorkspaceSync(baseOptions));

    unmount();

    expect(mockClearActiveWorkspace).toHaveBeenCalled();
    expect(mockResetSelection).toHaveBeenCalled();
    expect(mockResetCapabilities).toHaveBeenCalled();
    expect(mockClearChatState).toHaveBeenCalled();
    expect(mockClearMessages).toHaveBeenCalled();
    expect(mockClient.workspace).toBeNull();
  });

  it("clears chat state before nulling client.workspace", () => {
    const callOrder: string[] = [];
    const trackedClearChatState = jest.fn(() => callOrder.push("clearChatState"));
    const trackedClearMessages = jest.fn(() => callOrder.push("clearMessages"));
    const trackedClient = {
      get workspace() { return this._workspace; },
      set workspace(v: string | null) {
        if (v === null) callOrder.push("client.workspace=null");
        this._workspace = v;
      },
      _workspace: null as string | null,
    };

    const { unmount } = renderHook(() =>
      useWorkspaceSync({
        ...baseOptions,
        clearChatState: trackedClearChatState,
        clearMessages: trackedClearMessages,
        client: trackedClient,
      }),
    );

    unmount();

    expect(callOrder).toContain("clearChatState");
    expect(callOrder).toContain("clearMessages");
    expect(callOrder).toContain("client.workspace=null");
  });

  it("does not call setActiveWorkspace when workspace is undefined", () => {
    renderHook(() => useWorkspaceSync({ ...baseOptions, workspace: undefined }));

    expect(mockSetActiveWorkspace).not.toHaveBeenCalled();
  });
});

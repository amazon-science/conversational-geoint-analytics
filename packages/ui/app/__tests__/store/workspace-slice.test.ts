import { useWorkspaceStore } from "@/lib/store/workspace-slice";
import type { Workspace } from "@fangorn/core";

const mockWorkspace: Workspace = {
  id: "ws-test-1",
  name: "Test Workspace",
  workspace_type: "team",
  owner_id: "user-1",
  created_at: "2026-03-20T00:00:00Z",
  archived_at: null,
  settings: {},
};

beforeEach(() => {
  // Reset store state before each test
  useWorkspaceStore.setState({
    activeWorkspaceId: null,
    activeWorkspace: null,
  });
});

describe("useWorkspaceStore", () => {
  it("starts with null active workspace", () => {
    const state = useWorkspaceStore.getState();
    expect(state.activeWorkspaceId).toBeNull();
    expect(state.activeWorkspace).toBeNull();
  });

  it("sets active workspace", () => {
    useWorkspaceStore.getState().setActiveWorkspace("ws-test-1", mockWorkspace);

    const state = useWorkspaceStore.getState();
    expect(state.activeWorkspaceId).toBe("ws-test-1");
    expect(state.activeWorkspace).toEqual(mockWorkspace);
  });

  it("clears active workspace", () => {
    useWorkspaceStore.getState().setActiveWorkspace("ws-test-1", mockWorkspace);
    useWorkspaceStore.getState().clearActiveWorkspace();

    const state = useWorkspaceStore.getState();
    expect(state.activeWorkspaceId).toBeNull();
    expect(state.activeWorkspace).toBeNull();
  });

  it("replaces active workspace when setting a new one", () => {
    const secondWorkspace: Workspace = {
      ...mockWorkspace,
      id: "ws-test-2",
      name: "Second Workspace",
    };

    useWorkspaceStore.getState().setActiveWorkspace("ws-test-1", mockWorkspace);
    useWorkspaceStore
      .getState()
      .setActiveWorkspace("ws-test-2", secondWorkspace);

    const state = useWorkspaceStore.getState();
    expect(state.activeWorkspaceId).toBe("ws-test-2");
    expect(state.activeWorkspace?.name).toBe("Second Workspace");
  });
});

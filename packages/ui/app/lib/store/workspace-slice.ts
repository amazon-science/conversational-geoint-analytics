import { create } from "zustand";
import type { Workspace } from "@fangorn/core";

interface WorkspaceState {
  activeWorkspaceId: string | null;
  activeWorkspace: Workspace | null;
  setActiveWorkspace: (id: string, workspace: Workspace) => void;
  clearActiveWorkspace: () => void;
}

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  activeWorkspaceId: null,
  activeWorkspace: null,

  setActiveWorkspace: (id, workspace) =>
    set({ activeWorkspaceId: id, activeWorkspace: workspace }),

  clearActiveWorkspace: () =>
    set({ activeWorkspaceId: null, activeWorkspace: null }),
}));

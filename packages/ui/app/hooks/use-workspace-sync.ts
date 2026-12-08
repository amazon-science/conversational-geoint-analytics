"use client";

import { useEffect } from "react";

interface WorkspaceLike {
  id: string;
}

interface FangornClientLike {
  workspace: string | null;
}

interface UseWorkspaceSyncOptions<
  TWorkspace extends WorkspaceLike,
  TClient extends FangornClientLike,
> {
  workspace: TWorkspace | undefined;
  setActiveWorkspace: (id: string, workspace: TWorkspace) => void;
  clearActiveWorkspace: () => void;
  resetSelection: () => void;
  resetCapabilities: () => void;
  clearChatState: () => void;
  clearMessages: () => void;
  resetPlan: () => void;
  resetCitations: () => void;
  clearAnnotations: () => void;
  client: TClient;
}

/**
 * Syncs workspace state to the Zustand store and the SDK client header.
 *
 * Handles setting the active workspace when it loads and cleaning up
 * ALL stores when the layout unmounts (workspace switch or navigation away).
 */
export function useWorkspaceSync<
  TWorkspace extends WorkspaceLike,
  TClient extends FangornClientLike,
>({
  workspace,
  setActiveWorkspace,
  clearActiveWorkspace,
  resetSelection,
  resetCapabilities,
  clearChatState,
  clearMessages,
  resetPlan,
  resetCitations,
  clearAnnotations,
  client,
}: UseWorkspaceSyncOptions<TWorkspace, TClient>): void {
  useEffect(() => {
    if (workspace) {
      setActiveWorkspace(workspace.id, workspace);
      // eslint-disable-next-line react-hooks/immutability -- SDK client.workspace is an intentional mutable setter
      client.workspace = workspace.id;
    }
  }, [workspace, setActiveWorkspace, client]);

  useEffect(() => {
    return () => {
      clearActiveWorkspace();
      resetSelection();
      resetCapabilities();
      clearChatState();
      clearMessages();
      resetPlan();
      resetCitations();
      clearAnnotations();
      client.workspace = null;
    };
  }, [
    clearActiveWorkspace,
    resetSelection,
    resetCapabilities,
    clearChatState,
    clearMessages,
    resetPlan,
    resetCitations,
    clearAnnotations,
    client,
  ]);
}

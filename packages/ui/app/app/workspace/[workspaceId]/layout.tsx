"use client";

import { useWorkspaceSync } from "@/hooks/use-workspace-sync";
import { useParams, useRouter } from "next/navigation";
import { useWorkspace } from "@/hooks/use-workspaces";
import { httpStatus } from "@/lib/react-query";
import { useLoginRedirect } from "@/hooks/auth/use-auth-redirect";
import { LoadingIndicator } from "@/components/auth/auth-ui";
import { useWorkspaceStore, useViewportStore } from "@/lib/store";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useCapabilityStore } from "@/lib/store/capability-slice";
import { NotFoundError } from "@fangorn/core";
import { useFangorn } from "@fangorn/react";
import { AppHeader } from "@/components/header/app-header";
import { WorkspaceShell } from "@/components/workspace/workspace-shell";
import { FloatingViewport } from "@/components/viewport/floating-viewport";
import { useChatUIStore } from "@/lib/store/chat-ui-slice";
import { useMessageStore } from "@/lib/store/message/message-slice";
import { usePlanStore } from "@/lib/store/plan-slice";
import { useCitationStore } from "@/lib/store/citation-slice";
import { useAnnotationsStore } from "@/lib/store/annotations-slice";
import { useKeyboardShortcuts } from "@/hooks/use-keyboard-shortcuts";
import { useWorkspaceEvents } from "@/hooks/use-workspace-events";

export default function WorkspaceLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return <WorkspaceLayoutInner>{children}</WorkspaceLayoutInner>;
}

function WorkspaceLayoutInner({
  children,
}: {
  children: React.ReactNode;
}) {
  const params = useParams<{ workspaceId: string }>();
  const router = useRouter();
  const workspaceId = params.workspaceId;
  const client = useFangorn();
  const { data: workspace, isLoading, error } = useWorkspace(workspaceId);
  const setActiveWorkspace = useWorkspaceStore((s) => s.setActiveWorkspace);
  const clearActiveWorkspace = useWorkspaceStore((s) => s.clearActiveWorkspace);
  const floatingViewport = useViewportStore((s) => s.floatingViewport);

  useKeyboardShortcuts();

  // Subscribe to workspace-level events (alerts, scheduled execution lifecycle)
  useWorkspaceEvents(workspaceId);

  const resetSelection = useSelectionStore((s) => s.reset);
  const resetCapabilities = useCapabilityStore((s) => s.reset);
  const clearChatState = useChatUIStore((s) => s.clearChatState);
  const clearMessages = useMessageStore((s) => s.clearMessages);
  const resetPlan = usePlanStore((s) => s.reset);
  const resetCitations = useCitationStore((s) => s.reset);
  const clearAnnotations = useAnnotationsStore((s) => s.clearAnnotations);

  useWorkspaceSync({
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
  });

  const status = httpStatus(error);

  // Session expired mid-view (401): kick off the login flow (side effect lives
  // in a leaf hook — component files cannot call useEffect directly).
  useLoginRedirect(status === 401);

  if (isLoading) {
    return (
      <div className="flex flex-col h-full">
        <AppHeader />
        <div className="flex-1 flex items-center justify-center">
          <div className="animate-spin rounded-full h-8 w-8 border-2 border-t-transparent border-primary" />
        </div>
      </div>
    );
  }

  // Expired/absent session: show a "signing you back in" message while the
  // effect above drives the full-page redirect — never a blank or misleading
  // "not found" screen.
  if (status === 401) {
    return (
      <div className="flex flex-col h-full">
        <AppHeader />
        <LoadingIndicator message="Your session expired — signing you back in..." />
      </div>
    );
  }

  // Access-denied on a still-valid session (403): the user is signed in but
  // lacks a grant on this workspace. Say so explicitly rather than pretending
  // the workspace does not exist.
  if (status === 403) {
    return (
      <div className="flex flex-col h-full">
        <AppHeader />
        <div className="flex-1 flex items-center justify-center text-muted-foreground">
          <div className="text-center space-y-2">
            <p className="text-[15px] font-semibold text-foreground">
              You do not have access to this workspace
            </p>
            <button
              onClick={() => router.push("/home")}
              className="text-[12px] text-primary-text hover:underline"
            >
              Back to workspaces
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (error instanceof NotFoundError || (!isLoading && !workspace)) {
    return (
      <div className="flex flex-col h-full">
        <AppHeader />
        <div className="flex-1 flex items-center justify-center text-muted-foreground">
          <div className="text-center space-y-2">
            <p className="text-[15px] font-semibold text-foreground">
              Workspace not found
            </p>
            <button
              onClick={() => router.push("/home")}
              className="text-[12px] text-primary-text hover:underline"
            >
              Back to workspaces
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full">
      <AppHeader />
      <WorkspaceShell>{children}</WorkspaceShell>
      {floatingViewport && (
        <FloatingViewport type={floatingViewport.type} state={floatingViewport.state} />
      )}
    </div>
  );
}

"use client";

import { useState } from "react";
import Link from "next/link";
import { Users, UserPlus, Settings } from "lucide-react";
import type { WorkspaceSummary } from "@fangorn/core";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { ManageWorkspaceDialog } from "@/components/workspace/manage-workspace-dialog";

function roleColor(role: string): string {
  switch (role) {
    case "owner":
      return "bg-primary/10 text-primary-text";
    case "member":
      return "bg-info-subtle text-info-text";
    case "viewer":
      return "bg-warning-subtle text-warning-text";
    default:
      return "bg-muted text-muted-foreground";
  }
}

function formatDate(dateStr: string): string {
  return new Date(dateStr).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

export function WorkspaceCard({
  workspace,
}: {
  workspace: WorkspaceSummary;
}) {
  const popOut = useViewportStore((s) => s.popOutViewport);
  const floating = useViewportStore((s) => s.floatingViewport);
  const closeFloating = useViewportStore((s) => s.closeFloatingViewport);
  const [manageOpen, setManageOpen] = useState(false);

  function handleShare() {
    if (floating?.type === "members" && floating?.state?.workspaceId === workspace.id) {
      closeFloating();
    } else {
      popOut("members", { workspaceId: workspace.id });
    }
  }

  return (
    <>
      <Link href={`/workspace/${workspace.id}`} className="group block">
        <div className="rounded-md border border-border bg-card p-4 transition-all group-hover:border-primary/30 group-hover:shadow-sm h-full" data-testid="workspace-card">
          <div className="flex items-start justify-between gap-2 mb-3">
            <h3 className="text-[14px] font-medium text-foreground truncate">
              {workspace.name}
            </h3>
            <span
              className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${roleColor(workspace.role)}`}
            >
              {workspace.role}
            </span>
          </div>
          <div className="flex items-center gap-3 text-[11px] text-muted-foreground mb-3">
            <span className="flex items-center gap-1">
              <Users className="h-3 w-3" />
              {workspace.member_count}
            </span>
            <span>{formatDate(workspace.created_at)}</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={(e) => { e.preventDefault(); e.stopPropagation(); handleShare(); }}
              className="flex items-center gap-1 px-2 py-1 rounded text-[10px] font-medium text-muted-foreground hover:text-primary-text hover:bg-primary/10 transition-colors border border-border"
              title="Share workspace"
            >
              <UserPlus className="h-3 w-3" />
              Share
            </button>
            {workspace.role === "owner" && (
              <button
                onClick={(e) => { e.preventDefault(); e.stopPropagation(); setManageOpen(true); }}
                className="flex items-center gap-1 px-2 py-1 rounded text-[10px] font-medium text-muted-foreground hover:text-foreground hover:bg-muted transition-colors border border-border"
                title="Manage workspace"
              >
                <Settings className="h-3 w-3" />
                Manage
              </button>
            )}
          </div>
        </div>
      </Link>
      {manageOpen && (
        <ManageWorkspaceDialog
          workspaceId={workspace.id}
          open={manageOpen}
          onOpenChange={setManageOpen}
        />
      )}
    </>
  );
}

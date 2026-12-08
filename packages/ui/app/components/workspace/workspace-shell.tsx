"use client";

import { Layers } from "lucide-react";
import { useWorkspaceStore } from "@/lib/store";

export function WorkspaceShell({ children }: { children: React.ReactNode }) {
  const activeWorkspace = useWorkspaceStore((s) => s.activeWorkspace);

  if (!children || (Array.isArray(children) && children.length === 0)) {
    return (
      <div className="flex-1 flex items-center justify-center text-muted-foreground">
        <div className="text-center space-y-2">
          <Layers className="h-8 w-8 mx-auto opacity-20" />
          <p className="text-[12px]">No content yet</p>
          {activeWorkspace && (
            <p className="text-[11px] opacity-60">{activeWorkspace.name}</p>
          )}
        </div>
      </div>
    );
  }

  return <div className="flex-1 overflow-hidden">{children}</div>;
}

"use client";

import { useState } from "react";
import { Plus } from "lucide-react";
import { useWorkspaces } from "@/hooks/use-workspaces";
import { WorkspaceCard } from "@/components/workspace/workspace-card";
import { CreateWorkspaceDialog } from "@/components/workspace/create-workspace-dialog";
import { Button } from "@/components/ui/button";

export default function HomePage() {
  const [createOpen, setCreateOpen] = useState(false);
  const { data, isLoading } = useWorkspaces();

  const workspaces = data?.items ?? [];

  return (
    <div className="max-w-4xl mx-auto px-8 py-8">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-[24px] font-semibold text-foreground">
            Workspaces
          </h1>
          <p className="text-[12px] text-muted-foreground mt-1">
            Recent and shared workspaces
          </p>
        </div>
        <Button
          onClick={() => setCreateOpen(true)}
          size="sm"
          className="gap-1.5 text-[12px] font-medium rounded h-8 px-3 bg-primary text-primary-foreground hover:bg-accent-hover"
        >
          <Plus className="h-3.5 w-3.5" />
          Create workspace
        </Button>
      </div>

      {isLoading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {Array.from({ length: 3 }).map((_, i) => (
            <div
              key={i}
              className="h-[88px] rounded-md border border-border bg-muted/20 animate-pulse"
            />
          ))}
        </div>
      ) : workspaces.length === 0 ? (
        <div className="text-center py-16 text-muted-foreground">
          <p className="text-[12px]">
            No workspaces yet. Create one to get started.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {workspaces.map((ws) => (
            <WorkspaceCard key={ws.id} workspace={ws} />
          ))}
        </div>
      )}

      <CreateWorkspaceDialog open={createOpen} onOpenChange={setCreateOpen} />
    </div>
  );
}

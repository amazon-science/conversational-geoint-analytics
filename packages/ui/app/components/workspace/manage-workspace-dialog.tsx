"use client";

import { useState } from "react";
import { Trash2, Pencil } from "lucide-react";
import { useFangorn } from "@fangorn/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { WorkspaceType } from "@fangorn/core";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { apiErrorMessage } from "@/lib/react-query";

interface ManageWorkspaceDialogProps {
  workspaceId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function ManageWorkspaceDialog({
  workspaceId,
  open,
  onOpenChange,
}: ManageWorkspaceDialogProps) {
  const client = useFangorn();
  const queryClient = useQueryClient();

  const { data: workspace } = useQuery({
    queryKey: ["workspace", workspaceId],
    queryFn: () => client.warden.getWorkspace(workspaceId),
    enabled: open && !!workspaceId,
  });

  const [name, setName] = useState("");
  const [type, setType] = useState<WorkspaceType>("team");
  const [editingName, setEditingName] = useState(false);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [initializedFrom, setInitializedFrom] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (workspace && initializedFrom !== workspace.id) {
    setInitializedFrom(workspace.id);
    setName(workspace.name);
    setType(workspace.workspace_type);
  }

  const updateWorkspace = useMutation({
    mutationFn: (data: { name?: string; settings?: Record<string, unknown> }) =>
      client.warden.updateWorkspace(workspaceId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId] });
      onOpenChange(false);
    },
    // Keep the draft so the user can fix it and resubmit; nothing is
    // invalidated, so the stored name stays everywhere else.
    onError: (err) => setError(apiErrorMessage(err)),
  });

  const deleteWorkspace = useMutation({
    mutationFn: () => client.warden.deleteWorkspace(workspaceId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      onOpenChange(false);
    },
    onError: (err) => setError(apiErrorMessage(err)),
  });

  // Warden refuses to delete a personal workspace, so don't offer it.
  const isPersonal = workspace?.workspace_type === "personal";

  function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !workspace) return;
    setError(null);
    const changes: { name?: string } = {};
    if (name.trim() !== workspace.name) changes.name = name.trim();
    if (Object.keys(changes).length > 0) {
      updateWorkspace.mutate(changes);
    } else {
      onOpenChange(false);
    }
  }

  function handleClose(isOpen: boolean) {
    if (!isOpen) {
      setName("");
      setEditingName(false);
      setShowDeleteConfirm(false);
      setInitializedFrom(null);
      setError(null);
    }
    onOpenChange(isOpen);
  }

  if (!workspace) {
    return (
      <Dialog open={open} onOpenChange={handleClose}>
        <DialogContent className="sm:max-w-[400px] rounded-lg p-6">
          <div className="flex items-center justify-center h-20 text-muted-foreground text-sm">
            Loading...
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="sm:max-w-[400px] rounded-lg p-0 gap-0">
        <form onSubmit={handleSave}>
          <div className="px-6 pt-5 pb-4">
            <DialogHeader className="space-y-1 mb-5">
              <DialogTitle className="text-[15px] font-semibold">
                Manage workspace
              </DialogTitle>
              <DialogDescription className="text-[12px]">
                {isPersonal
                  ? "Rename your personal workspace. Personal workspaces cannot be deleted."
                  : "Update workspace settings or delete the workspace."}
              </DialogDescription>
            </DialogHeader>

            <div className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="manage-ws-name" className="text-[12px]">
                  Name
                </Label>
                {editingName ? (
                  <Input
                    id="manage-ws-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    onBlur={() => setEditingName(false)}
                    maxLength={255}
                    autoFocus
                    className="h-8 text-[12px] rounded"
                  />
                ) : (
                  <div className="flex items-center gap-2 h-8 px-3 rounded border border-border bg-muted/40">
                    <span className="flex-1 text-[12px] text-muted-foreground truncate">
                      {name}
                    </span>
                    <button
                      type="button"
                      onClick={() => setEditingName(true)}
                      className="shrink-0 text-muted-foreground hover:text-foreground transition-colors"
                      title="Edit name"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>
                  </div>
                )}
              </div>

              <div className="space-y-1.5">
                <Label className="text-[12px]">Type</Label>
                <div className="flex gap-1.5">
                  {(["personal", "team"] as const).map((t) => (
                    <button
                      key={t}
                      type="button"
                      onClick={() => setType(t)}
                      disabled
                      className={`rounded px-3 py-1 text-[11px] font-medium transition-colors ${
                        type === t
                          ? "bg-primary text-primary-foreground"
                          : "bg-secondary text-muted-foreground"
                      } disabled:opacity-70`}
                    >
                      {t.charAt(0).toUpperCase() + t.slice(1)}
                    </button>
                  ))}
                </div>
                <p className="text-[10px] text-muted-foreground">
                  Workspace type cannot be changed after creation.
                </p>
              </div>

              <div className="space-y-1.5">
                <Label className="text-[12px]">Info</Label>
                <div className="text-[11px] text-muted-foreground space-y-0.5">
                  <p>ID: <span className="font-mono text-foreground">{workspace.id}</span></p>
                  <p>Created: {new Date(workspace.created_at).toLocaleDateString()}</p>
                  {workspace.archived_at && (
                    <p className="text-warning-text">Archived: {new Date(workspace.archived_at).toLocaleDateString()}</p>
                  )}
                </div>
              </div>

              {error && (
                <p
                  role="alert"
                  className="rounded border border-destructive/40 bg-destructive/10 px-3 py-2 text-[11px] text-destructive-text"
                >
                  {error}
                </p>
              )}
            </div>
          </div>

          <DialogFooter className="border-t px-6 py-3">
            <div className="flex items-center justify-between w-full">
              <div>
                {isPersonal ? null : !showDeleteConfirm ? (
                  <button
                    type="button"
                    onClick={() => setShowDeleteConfirm(true)}
                    className="flex items-center justify-center w-7 h-7 rounded text-destructive-text hover:text-destructive-text hover:bg-destructive/10 transition-colors"
                    title="Delete workspace"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                ) : (
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      className="text-[11px] h-7"
                      disabled={deleteWorkspace.isPending}
                      onClick={() => {
                        setError(null);
                        deleteWorkspace.mutate();
                      }}
                    >
                      {deleteWorkspace.isPending ? "Deleting..." : "Confirm"}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-[11px] h-7"
                      onClick={() => setShowDeleteConfirm(false)}
                    >
                      Cancel
                    </Button>
                  </div>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="text-[12px] h-7"
                  onClick={() => handleClose(false)}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  size="sm"
                  className="text-[12px] h-7 rounded"
                  disabled={!name.trim() || updateWorkspace.isPending}
                >
                  {updateWorkspace.isPending ? "Saving..." : "Save"}
                </Button>
              </div>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

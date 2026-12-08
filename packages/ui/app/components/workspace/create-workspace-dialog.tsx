"use client";

import { useState } from "react";
import { useCreateWorkspace } from "@/hooks/use-workspaces";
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

interface CreateWorkspaceDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function CreateWorkspaceDialog({
  open,
  onOpenChange,
}: CreateWorkspaceDialogProps) {
  const [name, setName] = useState("");
  const createWorkspace = useCreateWorkspace();

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;

    createWorkspace.mutate(
      // The only type a user creates: personal workspaces are auto-provisioned
      // (the API refuses them here with 403) and there are no public ones.
      { name: name.trim(), workspace_type: "team" },
      {
        onSuccess: () => {
          setName("");
          onOpenChange(false);
        },
      },
    );
  };

  // Clear any prior error/state when the dialog is dismissed so a stale
  // message doesn't reappear the next time it's opened.
  const handleOpenChange = (next: boolean) => {
    if (!next) {
      createWorkspace.reset();
      setName("");
    }
    onOpenChange(next);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-[400px] rounded-lg p-0 gap-0">
        <form onSubmit={handleSubmit}>
          <div className="px-6 pt-5 pb-4">
            <DialogHeader className="space-y-1 mb-5">
              <DialogTitle className="text-[15px] font-semibold">
                Create workspace
              </DialogTitle>
              <DialogDescription className="text-[12px]">
                Set up a new workspace for your team or personal use.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="ws-name" className="text-[12px]">
                  Name
                </Label>
                <Input
                  id="ws-name"
                  placeholder="My workspace"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  maxLength={255}
                  autoFocus
                  className="h-8 text-[12px] rounded"
                />
              </div>
              {createWorkspace.isError && (
                <p
                  role="alert"
                  className="text-[12px] text-destructive-text"
                >
                  {createWorkspace.error instanceof Error
                    ? createWorkspace.error.message
                    : "Failed to create workspace. Please try again."}
                </p>
              )}
            </div>
          </div>
          <DialogFooter className="border-t px-6 py-3">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="text-[12px] h-7"
              onClick={() => handleOpenChange(false)}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              size="sm"
              className="text-[12px] h-7 rounded"
              disabled={!name.trim() || createWorkspace.isPending}
            >
              {createWorkspace.isPending ? "Creating..." : "Create"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

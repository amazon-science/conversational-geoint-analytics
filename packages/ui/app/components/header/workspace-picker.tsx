"use client";

import { ChevronDown, Layers } from "lucide-react";
import Link from "next/link";
import { useWorkspaceStore } from "@/lib/store";
import { useWorkspaces } from "@/hooks/use-workspaces";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export function WorkspacePicker() {
  const activeWorkspace = useWorkspaceStore((s) => s.activeWorkspace);
  const { data } = useWorkspaces();

  if (!activeWorkspace) return null;

  const workspaces = data?.items ?? [];

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          className="flex items-center gap-[6px] text-[10px] font-medium px-3 py-1.5 h-auto rounded-[4px] bg-white/10 text-white/80 hover:bg-white/20 hover:text-white transition-colors"
        >
          <Layers className="h-[12px] w-[12px] shrink-0" />
          <span className="truncate max-w-[180px]">
            {activeWorkspace.name}
          </span>
          <ChevronDown className="h-2 w-2 shrink-0 opacity-50" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-56">
        {workspaces.map((ws) => (
          <DropdownMenuItem key={ws.id} asChild className="text-[11px]">
            <Link
              href={`/workspace/${ws.id}`}
              className="flex items-center gap-2 w-full"
            >
              <Layers className="h-[11px] w-[11px] shrink-0 opacity-40" />
              <span className="truncate">{ws.name}</span>
              {ws.id === activeWorkspace.id && (
                <span className="ml-auto text-[10px] text-muted-foreground">
                  current
                </span>
              )}
            </Link>
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild className="text-[11px]">
          <Link href="/home" className="w-full">
            All workspaces
          </Link>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

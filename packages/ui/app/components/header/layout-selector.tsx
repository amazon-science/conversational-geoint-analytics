"use client";

import { LayoutGrid } from "lucide-react";
import { useViewportStore, useWorkspaceStore } from "@/lib/store";
import { PRESET_LAYOUTS } from "@/lib/types/viewport-types";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const PRESET_NAMES: Record<string, string> = {
  analysis: "Analysis",
  briefing: "Briefing",
  builder: "Builder",
};

export function LayoutSelector() {
  const activeWorkspace = useWorkspaceStore((s) => s.activeWorkspace);
  const loadPreset = useViewportStore((s) => s.loadPreset);

  if (!activeWorkspace) return null;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          className="flex items-center gap-[6px] text-[10px] font-medium px-3 py-1.5 h-auto rounded-[4px] bg-white/10 text-white/80 hover:bg-white/20 hover:text-white transition-colors"
        >
          <LayoutGrid className="h-[12px] w-[12px]" />
          <span>Layout</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-36">
        {Object.keys(PRESET_LAYOUTS).map((key) => (
          <DropdownMenuItem
            key={key}
            className="text-[11px]"
            onClick={() => loadPreset(key)}
          >
            {PRESET_NAMES[key] || key}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

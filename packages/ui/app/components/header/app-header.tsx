"use client";

import Link from "next/link";
import { TreePine, Home } from "lucide-react";
import { UserMenu } from "@/components/header/user-menu";
import { WorkspacePicker } from "@/components/header/workspace-picker";
import { LayoutSelector } from "@/components/header/layout-selector";
import { NotificationBell } from "@/components/header/notification-bell";
import { ShareButton } from "@/components/header/share-button";
import { useWorkspaceStore } from "@/lib/store";

export function AppHeader() {
  const activeWorkspace = useWorkspaceStore((s) => s.activeWorkspace);

  // Wraps onto extra rows at narrow widths / high zoom (WCAG 1.4.10 Reflow)
  // instead of pushing controls off-screen; stays one 38px row otherwise.
  return (
    <header className="flex min-h-[38px] shrink-0 flex-wrap items-center bg-app-header text-white px-4 py-0.5 gap-x-2.5 gap-y-1">
      <Link
        href="/home"
        className="flex items-center gap-1.5 pl-1.5 pr-2.5 rounded text-[10px] font-bold font-mono tracking-[2px] uppercase text-white/90 hover:text-white transition-colors"
      >
        <TreePine className="h-4 w-4 text-primary" />
        <span>Fangorn</span>
      </Link>

      {activeWorkspace && (
        <>
          <div className="w-px h-5 bg-white/20" />
          <Link
            href="/home"
            className="px-2 rounded text-white/50 hover:text-white/90 transition-colors"
            title="Home"
          >
            <Home className="h-[12px] w-[12px]" />
          </Link>
          <WorkspacePicker />
          <span className="text-[12px] text-white/30 font-normal">/</span>
          <LayoutSelector />
        </>
      )}

      <div className="flex-1" />

      {activeWorkspace && <ShareButton />}
      <NotificationBell />
      <UserMenu />
    </header>
  );
}

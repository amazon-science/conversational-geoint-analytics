"use client";

import { useParams } from "next/navigation";
import { useViewportStore } from "@/lib/store";
import { LayoutRenderer } from "@/components/viewport/layout-renderer";
import { ViewportShell } from "@/components/viewport/viewport-shell";
import { findNode } from "@/lib/store/viewport-slice";
import { useWorkspacePersistence } from "@/hooks/use-workspace-persistence";

export default function WorkspacePage() {
  const params = useParams<{ workspaceId: string }>();
  const layout = useViewportStore((s) => s.layout);
  const layoutHydrated = useViewportStore((s) => s.layoutHydrated);
  const maximizedViewportId = useViewportStore((s) => s.maximizedViewportId);

  useWorkspacePersistence(params.workspaceId);

  // Until the persisted layout resolves, the store holds a provisional
  // default. Rendering it would flash the wrong layout and let viewport
  // mounts mutate it; show a skeleton instead.
  if (!layoutHydrated) {
    return (
      <div className="flex-1 h-full p-[var(--density-workspace-padding)] bg-workspace-bg">
        <div className="h-full w-full rounded-lg bg-muted/30 animate-pulse" />
      </div>
    );
  }

  if (maximizedViewportId) {
    const node = findNode(layout, maximizedViewportId);
    if (node && node.type === "viewport") {
      return (
        <div className="flex-1 h-full p-[var(--density-workspace-padding)] bg-workspace-bg">
          <ViewportShell id={node.id} type={node.viewport} state={node.state} />
        </div>
      );
    }
  }

  return (
    <div className="flex-1 h-full p-[var(--density-workspace-padding)] bg-workspace-bg">
      <LayoutRenderer node={layout} />
    </div>
  );
}

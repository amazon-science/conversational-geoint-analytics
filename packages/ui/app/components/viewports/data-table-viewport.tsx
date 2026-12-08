"use client";

import { useCallback } from "react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useFocusSync } from "@/hooks/use-focus-sync";
import { explorerDetailState } from "@/lib/viewports/explorer-detail-state";
import { DataObjectList } from "./data-viewer/data-object-list";
import { DataObjectDetail } from "./data-viewer/data-object-detail";

type ViewMode = "list" | "detail";
type Tab = "rows" | "schema" | "metadata" | "lineage" | "export";

export function DataTableViewport({ id, state }: ViewportProps) {
  const viewMode = (state?.viewMode as ViewMode) ?? "list";
  const objectId = (state?.objectId as string) ?? null;
  const activeTab = (state?.tab as Tab) ?? "rows";
  const setViewportState = useViewportStore((s) => s.setViewportState);
  const setFocus = useSelectionStore((s) => s.setFocus);

  useFocusSync(id, objectId);

  const openObject = useCallback(
    (objId: string) => {
      setViewportState(id, explorerDetailState(objId));
      setFocus({ kind: "dataset", datasetId: objId });
    },
    [id, setViewportState, setFocus],
  );

  const closeObject = useCallback(
    () => setViewportState(id, { viewMode: "list", objectId: null }),
    [id, setViewportState],
  );

  const setTab = useCallback(
    (tab: Tab) => setViewportState(id, { tab }),
    [id, setViewportState],
  );

  if (viewMode === "detail" && objectId) {
    return (
      <DataObjectDetail
        viewportId={id}
        objectId={objectId}
        onBack={closeObject}
        activeTab={activeTab}
        onTabChange={setTab}
      />
    );
  }

  return <DataObjectList openObject={openObject} />;
}

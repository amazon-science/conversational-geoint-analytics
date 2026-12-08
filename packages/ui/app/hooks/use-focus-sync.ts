"use client";

import { useEffect, useRef } from "react";
import { useSelectionStore, focusedDatasetId as getFocusedDatasetId } from "@/lib/store/selection-slice";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { explorerDetailState } from "@/lib/viewports/explorer-detail-state";

export function useFocusSync(viewportId: string, currentObjectId: string | null) {
  const focusedDatasetId = useSelectionStore((s) => getFocusedDatasetId(s));
  const setViewportState = useViewportStore((s) => s.setViewportState);
  const prevFocusRef = useRef(focusedDatasetId);

  useEffect(() => {
    if (focusedDatasetId && focusedDatasetId !== prevFocusRef.current && focusedDatasetId !== currentObjectId) {
      setViewportState(viewportId, explorerDetailState(focusedDatasetId));
    }
    prevFocusRef.current = focusedDatasetId;
  }, [focusedDatasetId, currentObjectId, viewportId, setViewportState]);
}

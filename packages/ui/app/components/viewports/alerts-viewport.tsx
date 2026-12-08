"use client";

import { useCallback } from "react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useViewportStore } from "@/lib/store/viewport-slice";
import { AlertList } from "./alerts/alert-list";
import { AlertDetail } from "./alerts/alert-detail";

// Two modes only: the monitoring wall (list) and one monitor's "why?" (detail).
// There is no "create" mode — monitors are declared by scripts, never created
// from the UI. Navigation is persisted in the viewport's own state so a feed
// deep-link (setViewportStateByType) lands straight on a specific monitor.

type AlertViewMode = "list" | "detail";

export function AlertsViewport({ id, state }: ViewportProps) {
  const activeAlertId = (state?.alertId as string) ?? null;
  const viewMode: AlertViewMode =
    (state?.viewMode as AlertViewMode) ?? (activeAlertId ? "detail" : "list");
  const setViewportState = useViewportStore((s) => s.setViewportState);

  const openAlert = useCallback(
    (alertId: string) => setViewportState(id, { viewMode: "detail", alertId }),
    [id, setViewportState],
  );

  const closeAlert = useCallback(
    () => setViewportState(id, { viewMode: "list", alertId: null }),
    [id, setViewportState],
  );

  if (viewMode === "detail" && activeAlertId) {
    return <AlertDetail activeAlertId={activeAlertId} closeAlert={closeAlert} />;
  }
  return <AlertList openAlert={openAlert} />;
}

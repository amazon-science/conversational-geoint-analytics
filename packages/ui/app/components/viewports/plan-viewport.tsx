"use client";

import { useCallback } from "react";
import type { ViewportProps } from "@/components/viewport/viewport-registry";
import { useViewportStore } from "@/lib/store/viewport-slice";
import type { PlanViewMode } from "@/lib/store/plan-slice";
import { PlanList } from "./plan/plan-list";
import { PlanDetail } from "./plan/plan-detail";

export function PlanViewport({ id, state }: ViewportProps) {
  const viewMode = (state?.viewMode as PlanViewMode) ?? "list";
  const activePlanId = (state?.planId as string) ?? null;
  const setViewportState = useViewportStore((s) => s.setViewportState);

  const openPlan = useCallback(
    (planId: string) => setViewportState(id, { viewMode: "detail", planId }),
    [id, setViewportState],
  );

  const closePlan = useCallback(
    () => setViewportState(id, { viewMode: "list", planId: null }),
    [id, setViewportState],
  );

  switch (viewMode) {
    case "list":
      return <PlanList openPlan={openPlan} />;
    case "detail":
      return <PlanDetail activePlanId={activePlanId} closePlan={closePlan} />;
    default:
      return <PlanList openPlan={openPlan} />;
  }
}

/**
 * Plan (script) viewport state store.
 *
 * Tracks the active script and view mode for the plan viewport. Script data
 * itself is fetched via React Query hooks (use-plans.ts). A script is flat
 * (code + params + schedule) — there are no DAG nodes to select.
 */

import { create } from "zustand";

export type PlanViewMode = "list" | "detail";

interface PlanState {
  viewMode: PlanViewMode;
  activePlanId: string | null;

  setViewMode: (mode: PlanViewMode) => void;
  openPlan: (planId: string) => void;
  closePlan: () => void;
  reset: () => void;
}

export const usePlanStore = create<PlanState>((set) => ({
  viewMode: "list",
  activePlanId: null,

  setViewMode: (mode) => set({ viewMode: mode }),

  openPlan: (planId) => set({ activePlanId: planId, viewMode: "detail" }),

  closePlan: () => set({ activePlanId: null, viewMode: "list" }),

  reset: () => set({ viewMode: "list", activePlanId: null }),
}));

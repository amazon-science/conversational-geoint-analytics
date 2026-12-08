import { humanCron } from "@/components/viewports/plan/cron-model";
import { PlanLink } from "./object-link";
import type { ToolRenderer } from "./types";

interface ScheduleResult {
  script_id: string;
  schedule: {
    cron: string;
    timezone: string;
    enabled: boolean;
  };
  status: string;
}

function parse(result: unknown): ScheduleResult | null {
  const obj = typeof result === "string" ? (() => { try { return JSON.parse(result); } catch { return null; } })() : result;
  if (!obj || typeof obj !== "object") return null;
  const o = obj as Record<string, unknown>;
  if (o.schedule && o.status === "scheduled") return o as unknown as ScheduleResult;
  return null;
}

export const scheduleScriptRenderer: ToolRenderer = {
  match: (toolName) => toolName.includes("ScheduleScript"),

  summary: (_toolName, result) => {
    const s = parse(result);
    if (!s) return "Script scheduled";
    return `Scheduled: ${humanCron(s.schedule.cron)} (${s.schedule.timezone})`;
  },

  detail: (_toolName, result) => {
    const s = parse(result);
    if (!s) return null;
    return (
      <div className="mt-1 rounded-md border border-subtle bg-surface-elevated p-2 text-[11px] space-y-1">
        <div className="flex items-center gap-2">
          <span className="font-medium text-content-primary flex-1">
            {humanCron(s.schedule.cron)}
          </span>
          <PlanLink planId={s.script_id} />
        </div>
        <div className="text-content-tertiary text-[10px]">
          {s.schedule.timezone}
        </div>
      </div>
    );
  },
};

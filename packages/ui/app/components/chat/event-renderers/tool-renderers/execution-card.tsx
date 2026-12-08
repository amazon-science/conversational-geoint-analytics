import { ExecutionStatus } from "@fangorn/core";

import { PlanLink } from "./object-link";
import type { ToolRenderer } from "./types";

interface ExecutionSubmitted {
  execution_id: string;
  script_id: string;
  status: string;
  next_step?: string;
}

interface ExecutionStatusResult {
  execution_id?: string;
  status: string;
  progress?: number;
  current_node?: string;
  error?: string;
}

function parseSubmitted(result: unknown): ExecutionSubmitted | null {
  const obj = typeof result === "string" ? (() => { try { return JSON.parse(result); } catch { return null; } })() : result;
  if (!obj || typeof obj !== "object") return null;
  const o = obj as Record<string, unknown>;
  if (o.execution_id && o.script_id && o.status === "submitted") return o as unknown as ExecutionSubmitted;
  return null;
}

function parseStatus(result: unknown): ExecutionStatusResult | null {
  const obj = typeof result === "string" ? (() => { try { return JSON.parse(result); } catch { return null; } })() : result;
  if (!obj || typeof obj !== "object") return null;
  const o = obj as Record<string, unknown>;
  if (typeof o.status === "string" && EXECUTION_STATUSES.has(o.status)) {
    return o as unknown as ExecutionStatusResult;
  }
  return null;
}

const STATUS_COLORS: Record<string, string> = {
  submitted: "bg-blue-400/10 text-blue-500",
  queued: "bg-content-tertiary/10 text-content-tertiary",
  running: "bg-amber-400/10 text-amber-500",
  awaiting_training: "bg-blue-400/10 text-blue-500",
  completed: "bg-emerald-400/10 text-emerald-500",
  failed: "bg-red-400/10 text-red-500",
  timed_out: "bg-red-400/10 text-red-500",
  cancelling: "bg-orange-400/10 text-orange-500",
  cancelled: "bg-content-tertiary/10 text-content-secondary",
};

// Every status Entmoot reports for an execution: the ExecutionStatus enum plus
// the worker's "timed_out" terminal status.
const EXECUTION_STATUSES = new Set<string>([
  ...Object.values(ExecutionStatus),
  "timed_out",
]);

export const executeScriptRenderer: ToolRenderer = {
  match: (toolName) => toolName.includes("ExecuteScript"),

  summary: (_toolName, result) => {
    const sub = parseSubmitted(result);
    if (sub) return `Execution submitted: ${sub.execution_id.slice(0, 8)}...`;
    return "Script execution submitted";
  },

  detail: (_toolName, result) => {
    const sub = parseSubmitted(result);
    if (!sub) return null;
    return (
      <div className="mt-1 rounded-md border border-subtle bg-surface-elevated p-2 text-[11px] space-y-1">
        <div className="flex items-center gap-2">
          <span className="font-medium text-content-primary">Script Execution</span>
          <span className={`text-[9px] px-1.5 py-0.5 rounded-full ${STATUS_COLORS[sub.status] || STATUS_COLORS.queued}`}>
            {sub.status}
          </span>
        </div>
        <div className="text-content-tertiary font-mono text-[10px]">
          Execution: {sub.execution_id}
        </div>
        <div>
          <PlanLink planId={sub.script_id} label="Open script" />
        </div>
      </div>
    );
  },
};

export const executionStatusRenderer: ToolRenderer = {
  match: (toolName) => toolName.includes("GetExecutionStatus"),

  summary: (_toolName, result) => {
    const status = parseStatus(result);
    if (!status) return "Execution status";
    const parts = [`Status: ${status.status}`];
    if (status.progress != null) parts.push(`${Math.round(status.progress * 100)}%`);
    if (status.current_node) parts.push(status.current_node);
    return parts.join(" — ");
  },

  detail: (_toolName, result) => {
    const status = parseStatus(result);
    if (!status) return null;
    return (
      <div className="mt-1 rounded-md border border-subtle bg-surface-elevated p-2 text-[11px] space-y-1">
        <div className="flex items-center gap-2">
          <span className="font-medium text-content-primary">Execution Status</span>
          <span className={`text-[9px] px-1.5 py-0.5 rounded-full ${STATUS_COLORS[status.status] || STATUS_COLORS.queued}`}>
            {status.status}
          </span>
        </div>
        {status.progress != null && (
          <div className="w-full bg-surface-tertiary rounded-full h-1.5">
            <div
              className="bg-accent h-1.5 rounded-full transition-all"
              style={{ width: `${Math.round(status.progress * 100)}%` }}
            />
          </div>
        )}
        {status.current_node && (
          <div className="text-content-secondary">Current: {status.current_node}</div>
        )}
        {status.error && (
          <div className="text-error-text text-[10px] mt-1 p-1 rounded bg-red-500/5">
            {status.error}
          </div>
        )}
      </div>
    );
  },
};

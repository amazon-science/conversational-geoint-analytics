"use client";

/**
 * Run history and results for one script: the launched-run follower, the
 * expandable run rows, and the per-run output preview.
 *
 * Split from plan-detail so that file covers the script itself (schedule, code,
 * params) and this one covers its executions. PlanDetail consumes only
 * RunsSection and LaunchedRunStatus.
 */

import { useState } from "react";
import { ChevronRight, History } from "lucide-react";
import type { ExecutionRecord } from "@fangorn/core";
import { ResultPreview } from "./result-preview";
import { useRunDetail, useScriptRuns, useRunStatus } from "./use-plans";

const RUN_STATUS_COLOR: Record<string, string> = {
  completed: "text-emerald-500",
  failed: "text-red-500",
  running: "text-amber-500",
  queued: "text-content-tertiary",
  cancelled: "text-content-tertiary",
  timed_out: "text-red-500",
};

function _fmtWhen(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString();
}

function _fmtDuration(ms: number | null | undefined): string {
  if (ms == null) return "";
  if (ms < 1000) return `${ms}ms`;
  const s = ms / 1000;
  return s < 60 ? `${s.toFixed(1)}s` : `${Math.round(s / 60)}m`;
}

const RUN_STATUS_LABEL: Record<string, string> = {
  completed: "Run completed",
  failed: "Run failed",
  cancelled: "Run cancelled",
  timed_out: "Run timed out",
};

/**
 * Live status of the run this viewport just launched.
 *
 * ExecuteScript is submit-and-return (it does NOT wait), so a bare "Run started"
 * would never change. This follows the execution's own status until it reaches a
 * terminal state and reports the real outcome.
 */
export function LaunchedRunStatus({ executionId }: { executionId: string | null }) {
  const { data: run } = useRunStatus(executionId);

  // No id back from the tool (older payload / parse miss) — say what we know
  // rather than claiming an outcome we can't observe.
  if (!executionId) {
    return <span className="text-[10px] text-content-tertiary">Run submitted</span>;
  }

  const status = run?.status;
  if (!status || !RUN_STATUS_LABEL[status]) {
    return (
      <span className="text-[10px] text-amber-500">
        Running{status ? ` (${status})` : ""}…
      </span>
    );
  }
  return (
    <span
      className={`text-[10px] ${RUN_STATUS_COLOR[status] ?? "text-content-secondary"}`}
    >
      {RUN_STATUS_LABEL[status]}
    </span>
  );
}

type OutputRef = { id?: string; title?: string; name?: string };

/**
 * A run's outputs. Defaults to the LAST produced dataset — the run's terminal
 * result — with intermediate outputs one click away.
 */
function RunOutputs({ outputs }: { outputs: OutputRef[] }) {
  const withIds = outputs.filter((o) => typeof o.id === "string" && o.id);
  const terminal = withIds.length ? withIds[withIds.length - 1] : null;
  const [selected, setSelected] = useState<string | null>(terminal?.id ?? null);

  const labelFor = (o: OutputRef, i: number) =>
    o.title || o.name || o.id || `output ${i + 1}`;

  return (
    <div>
      <p className="text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
        Result
      </p>
      {/* Output picker — only when the run produced more than one dataset. */}
      {withIds.length > 1 && (
        <div className="mt-0.5 flex flex-wrap gap-1">
          {withIds.map((o, i) => {
            const isSel = selected === o.id;
            return (
              <button
                key={o.id}
                type="button"
                onClick={() => setSelected(o.id!)}
                aria-pressed={isSel}
                className={`px-1.5 py-0.5 text-[9px] rounded border ${
                  isSel
                    ? "border-accent text-primary-text bg-accent/10"
                    : "border-subtle text-content-tertiary hover:text-content-secondary"
                }`}
              >
                {labelFor(o, i)}
              </button>
            );
          })}
        </div>
      )}
      <div className="mt-1">
        {selected ? (
          <ResultPreview datasetId={selected} />
        ) : (
          // No id on any ref (older run payload) — name what we have.
          <ul className="space-y-0.5">
            {outputs.map((o, i) => (
              <li
                key={o.id ?? i}
                className="text-[10px] font-mono text-content-secondary break-all"
              >
                {labelFor(o, i)}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

/**
 * The expanded detail for one run: what it produced, or why it failed.
 *
 * Backed by Entmoot's durable execution record, so it keeps working after the
 * live status buffer has expired.
 */
function RunDetail({ executionId }: { executionId: string }) {
  const { data: run, isLoading, error } = useRunDetail(executionId);

  if (isLoading) {
    return (
      <p className="px-2 py-1.5 text-[10px] text-content-tertiary">
        Loading run…
      </p>
    );
  }
  if (error || !run) {
    return (
      <p className="px-2 py-1.5 text-[10px] text-error-text">
        Could not load this run.
      </p>
    );
  }

  const outputMessage = run.output_message as
    | { output_refs?: OutputRef[]; content?: string }
    | null
    | undefined;
  const outputs = outputMessage?.output_refs ?? [];
  const outputSummary = outputMessage?.content;
  return (
    <div className="px-2 py-1.5 space-y-1.5 bg-surface-elevated border-t border-subtle">
      <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-[10px]">
        <dt className="text-content-tertiary">Started</dt>
        <dd className="text-content-secondary">{_fmtWhen(run.started_at)}</dd>
        <dt className="text-content-tertiary">Finished</dt>
        <dd className="text-content-secondary">{_fmtWhen(run.completed_at)}</dd>
        <dt className="text-content-tertiary">Duration</dt>
        <dd className="text-content-secondary font-mono">
          {_fmtDuration(run.duration_ms) || "—"}
        </dd>
      </dl>

      {outputSummary && (
        <div>
          <p className="text-[9px] font-medium uppercase tracking-wide text-content-tertiary">
            Output
          </p>
          <pre className="mt-0.5 px-1.5 py-1 rounded bg-surface text-[10px] font-mono text-content-secondary whitespace-pre-wrap break-words max-h-40 overflow-y-auto">
            {outputSummary}
          </pre>
        </div>
      )}

      {outputs.length > 0 && <RunOutputs outputs={outputs} />}

      {run.error && (
        <div>
          <p className="text-[9px] font-medium uppercase tracking-wide text-error-text">
            Error
          </p>
          <pre className="mt-0.5 px-1.5 py-1 rounded bg-surface text-[10px] font-mono text-error-text whitespace-pre-wrap break-words max-h-48 overflow-y-auto">
            {run.error}
          </pre>
        </div>
      )}
    </div>
  );
}

/** Recent run history for a script — click a row to see that run's results. */
export function RunsSection({ scriptId }: { scriptId: string }) {
  const { data: runs, isLoading } = useScriptRuns(scriptId);
  const [openRunId, setOpenRunId] = useState<string | null>(null);

  return (
    <div>
      <h4 className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
        <History className="h-3 w-3" />
        Recent runs
      </h4>
      {isLoading ? (
        <p className="text-[10px] text-content-tertiary">Loading runs…</p>
      ) : !runs || runs.length === 0 ? (
        <p className="text-[10px] text-content-tertiary">
          No runs yet — use Run now to execute this script.
        </p>
      ) : (
        <div className="border border-subtle rounded overflow-hidden">
          {runs.map((run: ExecutionRecord) => {
            const isOpen = openRunId === run.id;
            return (
              <div key={run.id} className="border-b border-subtle last:border-b-0">
                <button
                  type="button"
                  aria-expanded={isOpen}
                  onClick={() => setOpenRunId(isOpen ? null : run.id)}
                  className="w-full flex items-center gap-2 px-2 py-1 text-[10px] text-left hover:bg-surface-elevated"
                >
                  <ChevronRight
                    className={`h-2.5 w-2.5 flex-shrink-0 text-content-tertiary transition-transform ${
                      isOpen ? "rotate-90" : ""
                    }`}
                  />
                  <span
                    className={`font-medium ${RUN_STATUS_COLOR[run.status] ?? "text-content-secondary"}`}
                  >
                    {run.status}
                  </span>
                  <span className="text-content-tertiary">
                    {_fmtWhen(run.started_at)}
                  </span>
                  <span className="ml-auto text-content-tertiary font-mono">
                    {_fmtDuration(run.duration_ms)}
                  </span>
                </button>
                {isOpen && <RunDetail executionId={run.id} />}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

"use client";

import { useState } from "react";
import type { Script } from "@fangorn/core";
import {
  Calendar,
  Check,
  Clock,
  Code2,
  Play,
  Trash2,
  ListOrdered,
  Workflow,
  X,
} from "lucide-react";
import { DetailHeader } from "@/components/ui/detail-header";
import { isGone } from "@/lib/react-query";
import { ScriptGraphView } from "./script-graph";
import { RunsSection, LaunchedRunStatus } from "./run-history";
import { ScheduleEditor, ScheduleCta } from "./schedule-editor";
import { localTimezone, formatInZone, humanCron } from "./cron-model";
import {
  usePlanDetail,
  useRunScript,
  useDeleteScript,
  useUnscheduleScript,
  useScheduleScript,
  useSaveScriptParams,
} from "./use-plans";

function parameterText(value: unknown): string {
  if (typeof value === "string") return value;
  return JSON.stringify(value) ?? "";
}

function parseParameter(raw: string, original: unknown): unknown {
  if (typeof original === "string") return raw;
  if (typeof original === "number") {
    const value = Number(raw);
    if (!Number.isFinite(value)) throw new Error("Enter a valid number");
    return value;
  }
  if (typeof original === "boolean") return raw === "true";
  try {
    return JSON.parse(raw);
  } catch {
    throw new Error("Enter valid JSON");
  }
}

function mutationErrorMessage(error: unknown, fallback: string): string | null {
  if (!error) return null;
  if (error instanceof Error && error.message.trim()) return error.message;
  if (typeof error === "object") {
    const candidate = error as { detail?: unknown; message?: unknown };
    if (typeof candidate.detail === "string" && candidate.detail.trim()) {
      return candidate.detail;
    }
    if (typeof candidate.message === "string" && candidate.message.trim()) {
      return candidate.message;
    }
  }
  return fallback;
}

function ActionError({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="text-[10px] text-error-text">
      {message}
    </p>
  );
}

interface PlanDetailProps {
  activePlanId: string | null;
  closePlan: () => void;
}


function ScheduleSummary({
  cron,
  timezone,
}: {
  cron: string;
  timezone: string;
}) {
  const human = humanCron(cron);
  return (
    <div className="flex items-center gap-1.5 text-[11px] text-content-secondary">
      <Calendar className="h-3 w-3 text-content-tertiary flex-shrink-0" />
      <span>{human}</span>
      <span className="text-content-tertiary">({timezone})</span>
    </div>
  );
}

export function PlanDetail({ activePlanId, closePlan }: PlanDetailProps) {
  const { data: script, isLoading, error } = usePlanDetail(activePlanId);

  // A 404 is AUTHORITATIVE: the script is gone, so it replaces the copy React
  // Query still holds rather than leaving Run now / Set a schedule / Delete
  // armed for a row that no longer exists. Any other error proves nothing about
  // the row, so a rendered script survives it — the next poll repairs the pane.
  const gone = isGone(error);

  if (script && !gone) {
    return (
      <PlanDetailContent key={script.id} script={script} closePlan={closePlan} />
    );
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full text-content-tertiary text-sm">
        Loading script...
      </div>
    );
  }

  // Both terminal states carry a header: a stale planId in the layout tree
  // (deleted script, workspace switch) would otherwise strand the pane here.
  return (
    <div className="flex flex-col h-full">
      <DetailHeader
        title={gone ? "No script here" : "Couldn't load script"}
        onBack={closePlan}
      />
      <div
        className={`mx-auto max-w-sm px-4 py-10 text-center text-xs leading-relaxed ${
          gone ? "text-content-tertiary" : "text-error-text"
        }`}
      >
        {gone
          ? "This script no longer exists. It may have been deleted, or it belongs to another workspace."
          : "Failed to load script"}
      </div>
    </div>
  );
}

interface PlanDetailContentProps {
  script: Script;
  closePlan: () => void;
}

function PlanDetailContent({ script, closePlan }: PlanDetailContentProps) {
  const runScript = useRunScript();
  const deleteScript = useDeleteScript();
  const unscheduleScript = useUnscheduleScript();
  const scheduleScript = useScheduleScript();
  const saveParams = useSaveScriptParams();
  const [editingSchedule, setEditingSchedule] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [parameterDrafts, setParameterDrafts] = useState<
    Record<string, string>
  >({});
  // The run this viewport just launched, so the action bar can follow it to a
  // terminal status instead of freezing on "started".
  const [launchedRunId, setLaunchedRunId] = useState<string | null>(null);

  const setParameterDraft = (key: string, value: string) => {
    setParameterDrafts((current) => ({ ...current, [key]: value }));
  };
  const paramEntries = Object.entries(script.params ?? {});
  const parameterOverrides: Record<string, unknown> = {};
  const parameterErrors: Record<string, string> = {};
  for (const [key, original] of paramEntries) {
    const raw = parameterDrafts[key] ?? parameterText(original);
    try {
      parameterOverrides[key] = parseParameter(raw, original);
    } catch (error) {
      parameterErrors[key] =
        error instanceof Error ? error.message : "Invalid value";
    }
  }
  const hasParameterErrors = Object.keys(parameterErrors).length > 0;
  // A draft reaches only the run it launches, so an edit the user wants a
  // SCHEDULED run to use has to be saved back onto the script.
  const parametersEdited = paramEntries.some(
    ([key, original]) =>
      key in parameterDrafts &&
      JSON.stringify(parameterOverrides[key]) !== JSON.stringify(original),
  );
  // An UNSCHEDULED script carries the "UTC" column default, which would pin a
  // brand-new schedule to UTC while next_run_at renders locally. Only an
  // EXISTING schedule's zone is authoritative; otherwise offer the viewer's.
  const scheduleTimezone = script.cron_schedule
    ? script.schedule_timezone
    : localTimezone();
  const runError = mutationErrorMessage(
    runScript.error,
    "Failed to start the run",
  );
  const deleteError = mutationErrorMessage(
    deleteScript.error,
    "Failed to delete the script",
  );
  const unscheduleError = mutationErrorMessage(
    unscheduleScript.error,
    "Failed to turn off the schedule",
  );
  const scheduleError = mutationErrorMessage(
    scheduleScript.error,
    "Failed to save the schedule",
  );
  const saveParamsError = mutationErrorMessage(
    saveParams.error,
    "Failed to save the parameters",
  );

  return (
    <div className="flex flex-col h-full">
      <DetailHeader title={script.name} onBack={closePlan}>
        {script.schedule_enabled && (
          <span className="text-[9px] font-medium text-primary-text bg-accent/10 px-1.5 py-0.5 rounded-full">
            Scheduled
          </span>
        )}
      </DetailHeader>

      {/* Action bar: run the script now or delete it — direct, no chat. */}
      <div className="flex items-center gap-2 px-4 py-2 border-b border-subtle">
        <button
          onClick={() =>
            runScript.mutate(
              { scriptId: script.id, parameterOverrides },
              {
                onSuccess: (executionId) => setLaunchedRunId(executionId),
              },
            )
          }
          disabled={runScript.isPending || hasParameterErrors}
          className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded bg-accent text-accent-foreground hover:bg-accent-hover disabled:opacity-50"
        >
          <Play className="h-2.5 w-2.5" />
          {runScript.isPending ? "Starting…" : "Run now"}
        </button>
        {runScript.isSuccess && (
          <LaunchedRunStatus executionId={launchedRunId} />
        )}
        <ActionError message={runError} />
        {confirmingDelete ? (
          // Two-step confirm — deleting a scheduled script stops its runs, so
          // never delete on a single click.
          <div className="ml-auto flex items-center gap-2">
            <span className="text-[10px] text-content-secondary">
              Delete this script?
            </span>
            <button
              onClick={() => {
                deleteScript.mutate(script.id, { onSuccess: closePlan });
              }}
              disabled={deleteScript.isPending}
              className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded bg-error text-white hover:bg-error/90 disabled:opacity-50"
            >
              <Trash2 className="h-2.5 w-2.5" />
              {deleteScript.isPending ? "Deleting…" : "Confirm"}
            </button>
            <button
              onClick={() => setConfirmingDelete(false)}
              disabled={deleteScript.isPending}
              className="px-2 py-1 text-[10px] font-medium rounded border border-subtle text-content-secondary hover:text-content-primary disabled:opacity-50"
            >
              Cancel
            </button>
            <ActionError message={deleteError} />
          </div>
        ) : (
          <button
            onClick={() => setConfirmingDelete(true)}
            className="ml-auto inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded border border-subtle text-content-secondary hover:text-error-text hover:border-error/40"
          >
            <Trash2 className="h-2.5 w-2.5" />
            Delete
          </button>
        )}
      </div>

      <div className="flex-1 overflow-y-auto px-4 py-3 space-y-4">
        {script.description && (
          <p className="text-xs text-content-secondary leading-relaxed">
            {script.description}
          </p>
        )}

        <RunsSection scriptId={script.id} />

        {/* Schedule — always shown, so an unscheduled plan can be scheduled
            here rather than only through chat. */}
        <div>
          <h4 className="text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
            Schedule
          </h4>
          {editingSchedule ? (
            <>
              <ScheduleEditor
                cron={script.cron_schedule}
                timezone={scheduleTimezone}
                isSaving={scheduleScript.isPending}
                onSave={(cron) =>
                  scheduleScript.mutate(
                    {
                      scriptId: script.id,
                      cron,
                      timezone: scheduleTimezone,
                    },
                    { onSuccess: () => setEditingSchedule(false) },
                  )
                }
                onCancel={() => setEditingSchedule(false)}
              />
              <ActionError message={scheduleError} />
            </>
          ) : script.cron_schedule ? (
            <>
              <div className="flex items-center gap-3 px-2 py-1.5 rounded border border-subtle bg-surface-elevated">
                <ScheduleSummary
                  cron={script.cron_schedule}
                  timezone={script.schedule_timezone}
                />
                <span
                  className={`ml-auto flex items-center gap-1 text-[9px] font-medium ${
                    script.schedule_enabled
                      ? "text-primary-text"
                      : "text-content-tertiary"
                  }`}
                >
                  <Clock className="h-2.5 w-2.5" />
                  {script.schedule_enabled ? "enabled" : "disabled"}
                </span>
                <button
                  onClick={() => setEditingSchedule(true)}
                  className="px-1.5 py-0.5 text-[9px] font-medium rounded border border-subtle text-content-secondary hover:text-primary-text hover:border-accent/40"
                >
                  Change
                </button>
                {/* Turn the schedule off without deleting the script — deleting
                    used to be the only way to stop a recurring run. */}
                {script.schedule_enabled && (
                  <button
                    onClick={() => unscheduleScript.mutate(script.id)}
                    disabled={unscheduleScript.isPending}
                    className="px-1.5 py-0.5 text-[9px] font-medium rounded border border-subtle text-content-secondary hover:text-error-text hover:border-error/40 disabled:opacity-50"
                  >
                    {unscheduleScript.isPending ? "Turning off…" : "Turn off"}
                  </button>
                )}
              </div>
              {script.next_run_at && (
                <p className="mt-1 text-[10px] text-content-tertiary">
                  Next run: {formatInZone(script.next_run_at, localTimezone())}
                </p>
              )}
              <ActionError message={unscheduleError} />
            </>
          ) : (
            <ScheduleCta onClick={() => setEditingSchedule(true)} />
          )}
        </div>

        {script.sdk_scopes.length > 0 && (
          <div>
            <h4 className="text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
              SDK Access
            </h4>
            <div className="flex flex-wrap gap-1">
              {script.sdk_scopes.map((scope) => (
                <span
                  key={scope}
                  className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-elevated border border-subtle text-content-tertiary"
                >
                  {scope}
                </span>
              ))}
            </div>
          </div>
        )}

        {paramEntries.length > 0 && (
          <div>
            <h4 className="text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
              Parameters
            </h4>
            <div className="border border-subtle rounded overflow-hidden">
              {paramEntries.map(([key, value]) => (
                <div
                  key={key}
                  className="grid grid-cols-[minmax(5rem,auto)_1fr] items-center gap-2 px-2 py-1 text-[10px] border-b border-subtle last:border-b-0"
                >
                  <label
                    htmlFor={`script-param-${key}`}
                    className="font-mono text-content-primary"
                  >
                    {key}
                  </label>
                  {typeof value === "boolean" ? (
                    <input
                      id={`script-param-${key}`}
                      aria-label={`Parameter ${key}`}
                      type="checkbox"
                      checked={
                        (parameterDrafts[key] ?? parameterText(value)) === "true"
                      }
                      onChange={(event) =>
                        setParameterDraft(key, String(event.target.checked))
                      }
                      className="h-3.5 w-3.5"
                    />
                  ) : typeof value === "object" && value !== null ? (
                    <textarea
                      id={`script-param-${key}`}
                      aria-label={`Parameter ${key}`}
                      value={parameterDrafts[key] ?? parameterText(value)}
                      onChange={(event) =>
                        setParameterDraft(key, event.target.value)
                      }
                      rows={2}
                      className="min-w-0 resize-y rounded border border-control bg-surface px-1.5 py-1 font-mono text-[10px] text-content-secondary"
                    />
                  ) : (
                    <input
                      id={`script-param-${key}`}
                      aria-label={`Parameter ${key}`}
                      type={typeof value === "number" ? "number" : "text"}
                      value={parameterDrafts[key] ?? parameterText(value)}
                      onChange={(event) =>
                        setParameterDraft(key, event.target.value)
                      }
                      className="min-w-0 rounded border border-control bg-surface px-1.5 py-1 font-mono text-[10px] text-content-secondary"
                    />
                  )}
                  {parameterErrors[key] && (
                    <span className="col-start-2 text-[9px] text-error-text">
                      {parameterErrors[key]}
                    </span>
                  )}
                </div>
              ))}
            </div>
            {parametersEdited && (
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() =>
                    saveParams.mutate(
                      { script, params: parameterOverrides },
                      { onSuccess: () => setParameterDrafts({}) },
                    )
                  }
                  disabled={saveParams.isPending || hasParameterErrors}
                  className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded bg-accent text-accent-foreground hover:bg-accent-hover disabled:opacity-50"
                >
                  <Check className="h-2.5 w-2.5" />
                  {saveParams.isPending ? "Saving…" : "Save defaults"}
                </button>
                <button
                  type="button"
                  onClick={() => setParameterDrafts({})}
                  disabled={saveParams.isPending}
                  className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded border border-subtle text-content-secondary hover:text-content-primary disabled:opacity-50"
                >
                  <X className="h-2.5 w-2.5" />
                  Revert
                </button>
                <span className="text-[9px] text-content-tertiary">
                  Unsaved — Run now uses these values; saving makes them the
                  defaults every scheduled run reads.
                </span>
                <ActionError message={saveParamsError} />
              </div>
            )}
          </div>
        )}

        {/* What this does — server-derived plain-English steps (no Python needed) */}
        {script.steps && script.steps.length > 0 && (
          <div>
            <h4 className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
              <ListOrdered className="h-3 w-3" />
              What this does
            </h4>
            <ol className="border border-subtle rounded overflow-hidden">
              {script.steps.map((step, i) => (
                <li
                  key={i}
                  className="flex items-start gap-2 px-2 py-1 text-[11px] text-content-secondary border-b border-subtle last:border-b-0"
                >
                  <span className="text-content-tertiary font-mono flex-shrink-0">
                    {i + 1}.
                  </span>
                  <span>{step}</span>
                </li>
              ))}
            </ol>
          </div>
        )}

        {/* Flow — the same steps as a dataflow diagram. Nodes/edges come from
            the backend's AST pass; this only draws them. */}
        {script.graph?.nodes?.length ? (
          <div>
            <h4 className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
              <Workflow className="h-3 w-3" />
              Flow
            </h4>
            <ScriptGraphView graph={script.graph} />
          </div>
        ) : null}

        <div>
          <h4 className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wide text-content-tertiary mb-1.5">
            <Code2 className="h-3 w-3" />
            Code
          </h4>
          <pre className="px-2 py-1.5 rounded bg-surface-elevated text-[10px] font-mono text-content-secondary overflow-x-auto whitespace-pre">
            {script.code}
          </pre>
        </div>
      </div>
    </div>
  );
}

"use client";

import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  ExternalLink,
  HelpCircle,
  Trash2,
} from "lucide-react";
import { DetailHeader, DetailHeaderAction } from "@/components/ui/detail-header";
import { cn } from "@/lib/utils";
import { useAlertDetail, useDeleteAlert } from "./use-alerts";
import { usePlanDetail } from "@/components/viewports/plan/use-plans";
import { useWorkspaceObject } from "@/hooks/use-workspace-objects";
import { handleUIAction } from "@/lib/store/ui-action-handler";
import { isGone } from "@/lib/react-query";
import type { AlertState } from "@fangorn/core";

// Pure "why is this alarming?" renderer. State, reason, evidence, and lineage
// entry points are all server-provided; the panel just presents them and offers
// two navigations (open the declaring script, open a source dataset) plus a
// delete. It never re-computes state.

function StateBadge({ state }: { state: AlertState }) {
  const map: Record<AlertState, { label: string; className: string; Icon: typeof AlertTriangle }> = {
    alarm: {
      label: "Alarm",
      className: "bg-red-400/10 text-red-500 border-red-400/20",
      Icon: AlertTriangle,
    },
    ok: {
      label: "OK",
      className: "bg-emerald-400/10 text-emerald-500 border-emerald-400/20",
      Icon: CheckCircle2,
    },
    unknown: {
      label: "Unknown",
      className: "bg-content-tertiary/10 text-content-tertiary border-subtle",
      Icon: HelpCircle,
    },
  };
  const { label, className, Icon } = map[state] ?? map.unknown;
  return (
    <span
      className={cn(
        "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold",
        className,
      )}
    >
      <Icon className="h-3.5 w-3.5" />
      {label}
    </span>
  );
}

function EvidenceRow({ label, value }: { label: string; value: unknown }) {
  const [expanded, setExpanded] = useState(false);
  // Objects/arrays get pretty-printed when expanded so nested evidence is
  // readable; scalars just show in full. Collapsed is a single truncated line.
  const isComplex = typeof value === "object" && value !== null;
  const full = isComplex ? JSON.stringify(value, null, 2) : String(value);
  const inline = isComplex ? JSON.stringify(value) : String(value);

  return (
    <button
      type="button"
      onClick={() => setExpanded((e) => !e)}
      aria-expanded={expanded}
      className="w-full rounded-md border border-subtle bg-surface-elevated px-3 py-2 text-left text-xs transition-colors hover:bg-surface-secondary"
    >
      <div className="flex items-center gap-2">
        <ChevronRight
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-content-tertiary transition-transform",
            expanded && "rotate-90",
          )}
        />
        <span className="font-medium text-content-secondary">{label}</span>
        {!expanded && (
          <span className="min-w-0 flex-1 truncate text-right font-mono text-content-primary">
            {inline}
          </span>
        )}
      </div>
      {expanded && (
        <pre className="mt-1.5 max-h-64 overflow-auto whitespace-pre-wrap break-words pl-[22px] font-mono text-xs leading-relaxed text-content-primary">
          {full}
        </pre>
      )}
    </button>
  );
}

function SourceDatasetLink({ datasetId }: { datasetId: string }) {
  const { data: obj } = useWorkspaceObject(datasetId);
  return (
    <button
      onClick={() => {
        handleUIAction({
          action: "set_active_dataset",
          params: { dataset_id: datasetId },
        });
        handleUIAction({
          action: "open_dataset",
          params: { dataset_id: datasetId },
        });
      }}
      className="flex w-full items-center gap-2 rounded-md border border-subtle bg-surface-elevated px-3 py-2 text-xs text-primary-text hover:bg-accent/5"
    >
      <span className="flex-1 truncate text-left font-mono text-content-secondary">
        {obj?.title || datasetId}
      </span>
      <ExternalLink className="h-3.5 w-3.5 shrink-0" />
    </button>
  );
}

interface AlertDetailProps {
  activeAlertId: string | null;
  closeAlert: () => void;
}

export function AlertDetail({ activeAlertId, closeAlert }: AlertDetailProps) {
  const { data: alert, isLoading, error } = useAlertDetail(activeAlertId);
  const deleteAlert = useDeleteAlert();
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const { data: linkedScript } = usePlanDetail(alert?.script_id ?? null);

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-content-tertiary">
        Loading alert...
      </div>
    );
  }

  // Three states used to collapse into one "not found", and none of them
  // rendered a header — so a stale `alertId` persisted in the layout tree (the
  // alert was deleted, or the workspace changed) left no way back to the list.
  //
  // A deleted alert arrives as a 404, not as empty data, so "missing" is read
  // off the error rather than off `!alert`. That 404 is AUTHORITATIVE: it
  // replaces the copy React Query still holds, because an on-call reader must
  // not keep seeing ALARM (with Acknowledge and Delete armed) for an alert that
  // no longer exists. Any other error proves nothing about the row, so a
  // rendered alert survives it and the next poll repairs the pane.
  const gone = isGone(error);
  if (!alert || gone) {
    const missing = gone || !error;
    return (
      <div className="flex h-full flex-col">
        <DetailHeader
          title={missing ? "No alert here" : "Couldn't load alert"}
          onBack={closeAlert}
          sticky
        />
        <div className="mx-auto max-w-sm px-4 py-10 text-center text-xs leading-relaxed text-content-tertiary">
          {missing
            ? "This alert no longer exists. It may have been deleted, or it belongs to another workspace."
            : "The alert could not be loaded. It may be a temporary problem — go back and try again."}
        </div>
      </div>
    );
  }

  const detailEntries = Object.entries(alert.details ?? {});

  return (
    <div className="flex h-full flex-col overflow-y-auto">
      <DetailHeader title={alert.name} onBack={closeAlert} sticky>
        <StateBadge state={alert.state} />
        {confirmingDelete ? (
          // Two-step confirm — deleting an alert removes its card and every
          // user's acknowledgement of it, so never delete on a single click
          // (matches the plans viewport's delete guard).
          <div className="flex items-center gap-2">
            <span className="text-xs text-content-secondary">Delete alert?</span>
            <DetailHeaderAction
              icon={Trash2}
              label={deleteAlert.isPending ? "Deleting…" : "Confirm"}
              variant="danger"
              disabled={deleteAlert.isPending}
              onClick={() =>
                deleteAlert.mutate(alert.id, { onSuccess: closeAlert })
              }
            />
            <DetailHeaderAction
              label="Cancel"
              disabled={deleteAlert.isPending}
              onClick={() => setConfirmingDelete(false)}
            />
          </div>
        ) : (
          <DetailHeaderAction
            icon={Trash2}
            label="Delete"
            onClick={() => setConfirmingDelete(true)}
          />
        )}
      </DetailHeader>

      <div className="space-y-5 px-4 py-4">
        {alert.description && (
          <p className="text-sm text-content-secondary">{alert.description}</p>
        )}

        <div
          className={cn(
            "rounded-md border px-3 py-2.5 text-sm leading-relaxed",
            alert.state === "alarm"
              ? "border-red-400/20 bg-red-400/5 text-red-600"
              : alert.state === "ok"
                ? "border-emerald-400/20 bg-emerald-400/5 text-emerald-600"
                : "border-subtle bg-surface-elevated text-content-secondary",
          )}
        >
          {alert.reason || "No reason reported."}
          {alert.state_changed_at && (
            <div className="mt-1.5 text-xs text-content-tertiary">
              State since {new Date(alert.state_changed_at).toLocaleString()}
            </div>
          )}
        </div>

        {detailEntries.length > 0 && (
          <section>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-content-tertiary">
              Evidence
            </h3>
            <div className="space-y-1.5">
              {detailEntries.map(([key, value]) => (
                <EvidenceRow key={key} label={key} value={value} />
              ))}
            </div>
          </section>
        )}

        {alert.source_dataset_ids.length > 0 && (
          <section>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-content-tertiary">
              Source datasets
            </h3>
            <div className="space-y-1.5">
              {alert.source_dataset_ids.map((id) => (
                <SourceDatasetLink key={id} datasetId={id} />
              ))}
            </div>
          </section>
        )}

        <section>
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-content-tertiary">
            Declared by
          </h3>
          <button
            onClick={() =>
              handleUIAction({
                action: "open_plan",
                params: { plan_id: alert.script_id },
              })
            }
            className="flex w-full items-center gap-2 rounded-md border border-subtle bg-surface-elevated px-3 py-2 text-xs text-primary-text hover:bg-accent/5"
          >
            <span className="flex-1 truncate text-left">
              {linkedScript?.name || alert.script_id}
            </span>
            <ExternalLink className="h-3.5 w-3.5 shrink-0" />
          </button>
        </section>
      </div>
    </div>
  );
}

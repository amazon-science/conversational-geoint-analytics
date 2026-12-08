"use client";

import { useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, HelpCircle } from "lucide-react";
import { formatDistanceToNow } from "date-fns";
import { cn } from "@/lib/utils";
import { useAlertList } from "./use-alerts";
import type { AlertState, AlertSummary } from "@fangorn/core";

// The card grid is a pure renderer: state, ordering, and reason all come from
// the server. Nothing here derives whether an alert is alarming — the card's
// colour IS the server's `state` column.

const STATE_STYLES: Record<
  AlertState,
  { card: string; label: string; dot: string; text: string }
> = {
  alarm: {
    card: "border-red-400/40 bg-red-400/10 hover:bg-red-400/15",
    label: "Alarm",
    dot: "bg-red-400",
    text: "text-red-500",
  },
  ok: {
    card: "border-emerald-400/30 bg-emerald-400/[0.06] hover:bg-emerald-400/10",
    label: "OK",
    dot: "bg-emerald-400",
    text: "text-emerald-500",
  },
  unknown: {
    card: "border-subtle bg-surface-elevated hover:bg-surface-secondary",
    label: "Unknown",
    dot: "bg-content-tertiary/40",
    text: "text-content-tertiary",
  },
};

function StateIcon({ state }: { state: AlertState }) {
  if (state === "alarm")
    return <AlertTriangle className="h-4 w-4 text-red-500" />;
  if (state === "ok")
    return <CheckCircle2 className="h-4 w-4 text-emerald-500" />;
  return <HelpCircle className="h-4 w-4 text-content-tertiary" />;
}

function AlertCard({
  alert,
  onOpen,
}: {
  alert: AlertSummary;
  onOpen: (id: string) => void;
}) {
  const style = STATE_STYLES[alert.state] ?? STATE_STYLES.unknown;
  const since = alert.state_changed_at
    ? formatDistanceToNow(new Date(alert.state_changed_at), { addSuffix: true })
    : null;

  return (
    <button
      onClick={() => onOpen(alert.id)}
      className={cn(
        "flex min-h-[104px] flex-col gap-2 rounded-lg border p-4 text-left transition-colors",
        style.card,
      )}
    >
      {/* Title gets the full top row so an alert's identity (e.g. the MMSI in
          dark-vessel-211111111) is legible — the state is carried by the icon
          here and the pill in the footer, not by stealing header width. */}
      <div className="flex items-center gap-2">
        <StateIcon state={alert.state} />
        <span
          className="min-w-0 flex-1 truncate text-sm font-semibold text-content-primary"
          title={alert.name}
        >
          {alert.name}
        </span>
      </div>
      {alert.reason && (
        <p className="line-clamp-2 text-xs leading-relaxed text-content-secondary">
          {alert.reason}
        </p>
      )}
      <div className="mt-auto flex items-center justify-between gap-2 text-[11px]">
        <span
          className={cn(
            "flex items-center gap-1.5 font-semibold uppercase tracking-wide",
            style.text,
          )}
        >
          <span className={cn("h-2 w-2 rounded-full", style.dot)} />
          {style.label}
        </span>
        {since && (
          <span className="truncate text-content-tertiary">
            {alert.state === "alarm" ? "Alarming " : "Changed "}
            {since}
          </span>
        )}
      </div>
    </button>
  );
}

interface AlertListProps {
  openAlert: (alertId: string) => void;
}

export function AlertList({ openAlert }: AlertListProps) {
  const { data: alerts, isLoading, error } = useAlertList();
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const rows = alerts ?? [];
    if (!q) return rows;
    return rows.filter(
      (a) =>
        a.name.toLowerCase().includes(q) ||
        a.reason.toLowerCase().includes(q) ||
        a.description.toLowerCase().includes(q),
    );
  }, [alerts, query]);

  const alarmingCount = useMemo(
    () => (alerts ?? []).filter((a) => a.state === "alarm").length,
    [alerts],
  );

  if (error) {
    return (
      <div className="flex h-full items-center justify-center px-4 text-center text-sm text-content-tertiary">
        Couldn&apos;t load alerts: {(error as Error).message}
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 border-b border-chrome-border px-4 py-2.5">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search alerts..."
          className="h-8 flex-1 rounded-md border border-control bg-surface px-2.5 text-xs text-content-primary placeholder:text-content-tertiary"
        />
        {alarmingCount > 0 && (
          <span className="flex items-center gap-1.5 whitespace-nowrap text-xs font-semibold text-red-500">
            <span className="h-2 w-2 rounded-full bg-red-400" />
            {alarmingCount} alarming
          </span>
        )}
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        {isLoading ? (
          <div className="py-10 text-center text-xs text-content-tertiary">
            Loading alerts...
          </div>
        ) : filtered.length === 0 ? (
          <div className="mx-auto max-w-sm py-10 text-center text-xs leading-relaxed text-content-tertiary">
            {alerts && alerts.length > 0
              ? "No alerts match your search."
              : "No alerts yet. A script declares one by calling alerts.alarm(...) / alerts.ok(...) in its body."}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {filtered.map((alert) => (
              <AlertCard key={alert.id} alert={alert} onOpen={openAlert} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

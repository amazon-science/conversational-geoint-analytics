"use client";

import { useState } from "react";
import { Calendar, Clock, LayoutGrid, List, Search } from "lucide-react";
import type { ScriptSummary } from "@fangorn/core";
import { usePlanList } from "./use-plans";
import { humanCron, nextRunSortKey, relativeToNow } from "./cron-model";
import { useNow } from "@/hooks/use-now";

interface PlanListProps {
  openPlan: (planId: string) => void;
}

type ViewMode = "cards" | "table";

/**
 * Order plans by what fires soonest.
 *
 * Scheduled plans come first ascending by next run; unscheduled ones sink to the
 * bottom (see nextRunSortKey) and tie-break by name so the list is stable
 * instead of reshuffling on every poll.
 */
function sortByNextRun(scripts: ScriptSummary[]): ScriptSummary[] {
  return [...scripts].sort((a, b) => {
    const ka = nextRunSortKey(a.next_run_at);
    const kb = nextRunSortKey(b.next_run_at);
    if (ka !== kb) return ka - kb;
    return (a.name || "").localeCompare(b.name || "");
  });
}

/** Scheduled / not-scheduled pill. */
function ScheduleBadge({ script }: { script: ScriptSummary }) {
  if (!script.schedule_enabled) {
    return (
      <span className="inline-flex items-center gap-1 text-[9px] text-content-tertiary">
        <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-content-tertiary/50" />
        Not scheduled
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 text-[9px] font-medium text-primary-text">
      <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-accent" />
      Scheduled
    </span>
  );
}

/** Last-run outcome, so a card shows health at a glance. */
function LastRun({ script }: { script: ScriptSummary }) {
  if (!script.last_run_at) {
    return <span className="text-[9px] text-content-tertiary">Never run</span>;
  }
  return (
    <span className="text-[9px] text-content-tertiary">
      last run {new Date(script.last_run_at).toLocaleString()}
    </span>
  );
}

function PlanCard({
  script,
  now,
  onOpen,
}: {
  script: ScriptSummary;
  now: number;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      title={script.description || script.name || undefined}
      className="flex flex-col gap-0.5 p-1.5 text-left rounded border border-subtle bg-surface-elevated hover:border-accent/40 min-w-0"
    >
      {/* Two lines max for the title so a long name can't stretch the card. */}
      <span className="text-[10px] font-medium leading-tight text-content-primary line-clamp-2 break-words">
        {script.name || "Untitled Script"}
      </span>
      <ScheduleBadge script={script} />
      {script.cron_schedule ? (
        <span className="flex items-center gap-1 text-[9px] text-content-secondary min-w-0">
          <Calendar aria-hidden className="h-2 w-2 flex-shrink-0" />
          <span className="truncate">{humanCron(script.cron_schedule)}</span>
        </span>
      ) : null}
      {script.next_run_at ? (
        <span className="flex items-center gap-1 text-[9px] font-medium text-primary-text min-w-0">
          <Clock aria-hidden className="h-2 w-2 flex-shrink-0" />
          <span className="truncate">
            next {relativeToNow(script.next_run_at, now)}
          </span>
        </span>
      ) : null}
      <LastRun script={script} />
    </button>
  );
}

function PlanTable({
  scripts,
  now,
  openPlan,
}: {
  scripts: ScriptSummary[];
  now: number;
  openPlan: (id: string) => void;
}) {
  return (
    <table className="w-full text-[10px]">
      <thead>
        <tr className="text-content-tertiary text-left">
          <th className="font-medium px-2 py-1">Name</th>
          <th className="font-medium px-2 py-1">Schedule</th>
          <th className="font-medium px-2 py-1">Next run</th>
          <th className="font-medium px-2 py-1">Last run</th>
        </tr>
      </thead>
      <tbody>
        {scripts.map((s) => (
          <tr
            key={s.id}
            onClick={() => openPlan(s.id)}
            className="border-t border-subtle cursor-pointer hover:bg-surface-elevated"
          >
            <td className="px-2 py-1 text-content-primary">
              {s.name || "Untitled Script"}
            </td>
            <td className="px-2 py-1 text-content-secondary">
              {s.cron_schedule ? humanCron(s.cron_schedule) : "—"}
            </td>
            <td className="px-2 py-1 text-content-secondary">
              {s.next_run_at ? relativeToNow(s.next_run_at, now) : "—"}
            </td>
            <td className="px-2 py-1 text-content-tertiary">
              {s.last_run_at
                ? new Date(s.last_run_at).toLocaleString()
                : "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/**
 * The plans list: cards by default, table on demand, both ordered by what runs
 * next so a scheduled plan's upcoming fire is the first thing you see.
 */
export function PlanList({ openPlan }: PlanListProps) {
  const { data: scripts, isLoading, error } = usePlanList();
  const [view, setView] = useState<ViewMode>("cards");
  const [query, setQuery] = useState("");
  // Ticks once a minute so the "next in ..." countdowns stay honest without a
  // re-render storm. Impure clock reads live in the hook, not in render.
  const now = useNow(60_000);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full text-content-tertiary text-sm">
        Loading scripts...
      </div>
    );
  }
  if (error) {
    return (
      <div className="flex items-center justify-center h-full text-error-text text-sm">
        Failed to load scripts
      </div>
    );
  }

  const q = query.trim().toLowerCase();
  const filtered = (scripts || []).filter((s) =>
    !q
      ? true
      : `${s.name || ""} ${s.description || ""}`.toLowerCase().includes(q),
  );
  const ordered = sortByNextRun(filtered);

  return (
    <div className="flex flex-col h-full">
      <div className="flex items-center gap-2 px-2 py-1.5 border-b border-subtle">
        <div className="relative flex-1">
          <Search
            aria-hidden
            className="absolute left-1.5 top-1/2 -translate-y-1/2 h-3 w-3 text-content-tertiary"
          />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search scripts..."
            aria-label="Search scripts"
            className="w-full pl-6 pr-2 py-1 text-[10px] rounded bg-surface border border-control text-content-primary"
          />
        </div>
        <div className="flex items-center gap-0.5" role="group" aria-label="View">
          <button
            type="button"
            onClick={() => setView("cards")}
            aria-pressed={view === "cards"}
            title="Cards"
            className={`p-1 rounded border ${
              view === "cards"
                ? "border-accent text-primary-text bg-accent/10"
                : "border-subtle text-content-tertiary hover:text-content-secondary"
            }`}
          >
            <LayoutGrid className="h-3 w-3" />
          </button>
          <button
            type="button"
            onClick={() => setView("table")}
            aria-pressed={view === "table"}
            title="Table"
            className={`p-1 rounded border ${
              view === "table"
                ? "border-accent text-primary-text bg-accent/10"
                : "border-subtle text-content-tertiary hover:text-content-secondary"
            }`}
          >
            <List className="h-3 w-3" />
          </button>
        </div>
      </div>

      <p className="px-2 py-1 text-[9px] text-content-tertiary">
        sorted by next scheduled run
      </p>

      <div className="flex-1 overflow-y-auto px-2 pb-2">
        {ordered.length === 0 ? (
          <p className="text-[10px] text-content-tertiary py-2">
            {q ? "No scripts match your search" : "No scripts in this workspace"}
          </p>
        ) : view === "cards" ? (
          /* auto-fill + a minimum track width makes cards pack side by side and
             reflow with the viewport. A container query (`@md:`) would need an
             `@container` ancestor the viewport shell doesn't declare, so it
             silently never matched and every card stretched full width. */
          <div className="grid gap-1.5 [grid-template-columns:repeat(auto-fill,minmax(150px,1fr))]">
            {ordered.map((s) => (
              <PlanCard
                key={s.id}
                script={s}
                now={now}
                onOpen={() => openPlan(s.id)}
              />
            ))}
          </div>
        ) : (
          <PlanTable scripts={ordered} now={now} openPlan={openPlan} />
        )}
      </div>
    </div>
  );
}

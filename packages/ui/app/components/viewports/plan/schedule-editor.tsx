"use client";

import { useState } from "react";
import { Calendar, Check, ChevronRight, X } from "lucide-react";
import {
  cronToSpec,
  cronValidationError,
  specToCron,
  describeSpec,
  parseTimeValue,
  timeValue,
  MINUTE_STEPS,
  WEEKDAY_LABELS,
  type Frequency,
  type ScheduleSpec,
} from "./cron-model";

/** Frequencies offered as radio options, in the order people ask for them. */
const OPTIONS: { value: Frequency; label: string }[] = [
  { value: "minutes", label: "Every few minutes" },
  { value: "hourly", label: "Every hour" },
  { value: "daily", label: "Every day" },
  { value: "weekdays", label: "Every weekday" },
  { value: "weekly", label: "Every week" },
  { value: "monthly", label: "Every month" },
  { value: "custom", label: "Custom (cron)" },
];

/** Frequencies that take a time-of-day. */
const HAS_TIME: Frequency[] = ["daily", "weekdays", "weekly", "monthly"];

interface ScheduleEditorProps {
  /** The script's current cron, or null when unscheduled. */
  cron: string | null;
  timezone: string;
  isSaving?: boolean;
  onSave: (cron: string) => void;
  onCancel: () => void;
}

/**
 * Set or change how often a plan runs, without writing cron.
 *
 * Presets cover what people actually ask for; the raw cron stays reachable under
 * "Advanced" so an existing hand-written schedule is never lost (an unmodelled
 * cron opens as Custom with its original text — see cron-model).
 */
export function ScheduleEditor({
  cron,
  timezone,
  isSaving = false,
  onSave,
  onCancel,
}: ScheduleEditorProps) {
  const [spec, setSpec] = useState<ScheduleSpec>(() => cronToSpec(cron));
  const [showAdvanced, setShowAdvanced] = useState(
    () => cronToSpec(cron).frequency === "custom",
  );

  const patch = (next: Partial<ScheduleSpec>) =>
    setSpec((prev) => ({ ...prev, ...next }));

  const built = specToCron(spec);
  const validationError = built
    ? cronValidationError(built)
    : "Enter a cron expression";
  const canSave = validationError === null;

  return (
    <div className="space-y-2 px-2 py-2 rounded border border-subtle bg-surface-elevated">
      <p className="text-[10px] font-medium uppercase tracking-wide text-content-tertiary">
        Run this plan
      </p>

      <div
        role="radiogroup"
        aria-label="How often to run this plan"
        className="space-y-0.5"
      >
        {OPTIONS.map((opt) => {
          const selected = spec.frequency === opt.value;
          return (
            <div key={opt.value} className="flex items-center gap-2">
              <button
                type="button"
                role="radio"
                aria-checked={selected}
                onClick={() => patch({ frequency: opt.value })}
                className={`flex items-center gap-1.5 px-1.5 py-0.5 text-[11px] rounded ${
                  selected
                    ? "text-primary-text font-medium"
                    : "text-content-secondary hover:text-content-primary"
                }`}
              >
                <span
                  aria-hidden
                  className={`h-2 w-2 rounded-full border ${
                    selected ? "bg-accent border-accent" : "border-subtle"
                  }`}
                />
                {opt.label}
              </button>

              {/* Inline refinement for the selected option only, so the form
                  stays one short column instead of a wall of controls. */}
              {selected && opt.value === "minutes" && (
                <select
                  aria-label="Minutes between runs"
                  value={spec.everyMinutes ?? 5}
                  onChange={(e) =>
                    patch({ everyMinutes: Number(e.target.value) })
                  }
                  className="text-[10px] bg-surface border border-control rounded px-1 py-0.5 text-content-primary"
                >
                  {MINUTE_STEPS.map((n) => (
                    <option key={n} value={n}>
                      every {n} min
                    </option>
                  ))}
                </select>
              )}

              {selected && opt.value === "hourly" && (
                <select
                  aria-label="Minutes past the hour"
                  value={spec.minute ?? 0}
                  onChange={(e) => patch({ minute: Number(e.target.value) })}
                  className="text-[10px] bg-surface border border-control rounded px-1 py-0.5 text-content-primary"
                >
                  {[0, 15, 30, 45].map((n) => (
                    <option key={n} value={n}>
                      at :{String(n).padStart(2, "0")}
                    </option>
                  ))}
                </select>
              )}

              {selected && opt.value === "weekly" && (
                <select
                  aria-label="Day of week"
                  value={spec.weekday ?? 1}
                  onChange={(e) => patch({ weekday: Number(e.target.value) })}
                  className="text-[10px] bg-surface border border-control rounded px-1 py-0.5 text-content-primary"
                >
                  {WEEKDAY_LABELS.map((label, i) => (
                    <option key={label} value={i}>
                      {label}
                    </option>
                  ))}
                </select>
              )}

              {selected && opt.value === "monthly" && (
                <select
                  aria-label="Day of month"
                  value={spec.monthDay ?? 1}
                  onChange={(e) => patch({ monthDay: Number(e.target.value) })}
                  className="text-[10px] bg-surface border border-control rounded px-1 py-0.5 text-content-primary"
                >
                  {Array.from({ length: 31 }, (_, i) => i + 1).map((d) => (
                    <option key={d} value={d}>
                      day {d}
                    </option>
                  ))}
                </select>
              )}

              {selected && HAS_TIME.includes(opt.value) && (
                <input
                  type="time"
                  aria-label="Time of day"
                  value={timeValue(spec)}
                  onChange={(e) => {
                    const parsed = parseTimeValue(e.target.value);
                    if (parsed) patch(parsed);
                  }}
                  className="text-[10px] bg-surface border border-control rounded px-1 py-0.5 text-content-primary"
                />
              )}
            </div>
          );
        })}
      </div>

      {/* What the user just chose, in words — echoes the CONTROLS, so it can
          never disagree with them. */}
      <p className="text-[10px] text-content-secondary">
        {describeSpec(spec)}{" "}
        <span className="text-content-tertiary">({timezone})</span>
      </p>

      {/* Raw cron: always reachable, and the only editor for a shape the
          builder doesn't model. */}
      <div>
        <button
          type="button"
          onClick={() => setShowAdvanced((v) => !v)}
          aria-expanded={showAdvanced}
          className="inline-flex items-center gap-1 text-[10px] text-content-tertiary hover:text-content-secondary"
        >
          <ChevronRight
            className={`h-2.5 w-2.5 transition-transform ${showAdvanced ? "rotate-90" : ""}`}
          />
          Advanced (cron)
        </button>
        {showAdvanced && (
          <div className="mt-1">
            <input
              type="text"
              aria-label="Cron expression"
              aria-invalid={validationError !== null}
              aria-describedby={
                validationError ? "schedule-cron-error" : undefined
              }
              value={
                spec.frequency === "custom" ? (spec.cron ?? "") : (built ?? "")
              }
              onChange={(e) =>
                patch({ frequency: "custom", cron: e.target.value })
              }
              placeholder="0 9 * * 1-5"
              className="w-full font-mono text-[10px] bg-surface border border-control rounded px-1.5 py-1 text-content-primary"
            />
            <p className="mt-0.5 text-[9px] text-content-tertiary">
              Five fields: minute hour day-of-month month day-of-week
            </p>
          </div>
        )}
      </div>

      <div className="flex items-center gap-2 pt-0.5">
        <button
          type="button"
          onClick={() => built && onSave(built)}
          disabled={!canSave || isSaving}
          className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded bg-accent text-accent-foreground hover:bg-accent-hover disabled:opacity-50"
        >
          <Check className="h-2.5 w-2.5" />
          {isSaving ? "Saving…" : "Save schedule"}
        </button>
        <button
          type="button"
          onClick={onCancel}
          disabled={isSaving}
          className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded border border-subtle text-content-secondary hover:text-content-primary disabled:opacity-50"
        >
          <X className="h-2.5 w-2.5" />
          Cancel
        </button>
        {validationError && (
          <span id="schedule-cron-error" className="text-[9px] text-error-text">
            {validationError}
          </span>
        )}
      </div>
    </div>
  );
}

/** The "not scheduled yet" affordance — opens the editor. */
export function ScheduleCta({ onClick }: { onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded border border-subtle text-content-secondary hover:text-primary-text hover:border-accent/40"
    >
      <Calendar className="h-2.5 w-2.5" />
      Set a schedule
    </button>
  );
}

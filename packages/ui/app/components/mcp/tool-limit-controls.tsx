"use client";

import { useState } from "react";
import {
  MAX_CALLS_PER_MINUTE,
  MIN_CALLS_PER_MINUTE,
  isValidCallsPerMinute,
} from "@fangorn/core";
import { cn } from "@/lib/utils";
import { apiErrorMessage, isRevisionConflict } from "@/lib/react-query";

/**
 * The per-user rate-limit field the MCP registry explorer shows on each tool
 * and on each server.
 *
 * The field shows the EFFECTIVE limit — the stored value, or the default the
 * backend reports (`rate_limit_defaults`) with a "default" tag — and can set a
 * new one or reset it to the default. The explorer renders it only for
 * `can('platform:admin')`; the settings routes are platform-admin gated
 * server-side regardless. Saving goes through `useToolLimitEdits`.
 */

const BUTTON =
  "text-[10px] px-2 py-0.5 rounded bg-muted text-content-secondary hover:text-content-primary disabled:opacity-50";

/**
 * A per-user calls-per-minute limit, prefilled with the EFFECTIVE value.
 *
 * `current` is the explicitly stored limit, if any; with none, the input shows
 * `defaultValue` and carries a muted "default" tag — unset is not unlimited.
 * Set stores whatever is typed, so pinning a value equal to the default is
 * allowed; it is disabled only for an invalid number or an unchanged explicit
 * value. "Use default" removes the stored entry and is enabled only when
 * one exists. Callers key it by the stored and default values so a successful
 * save (or a refetch after a conflict) resets the draft to what is stored.
 */
export function RateLimitField({
  label,
  current,
  defaultValue,
  disabled,
  onSet,
  onReset,
}: {
  label: string;
  current: number | undefined;
  defaultValue: number;
  disabled: boolean;
  onSet: (value: number) => void;
  onReset: () => void;
}) {
  const [draft, setDraft] = useState(String(current ?? defaultValue));
  const parsed = Number(draft);
  const valid = draft.trim() !== "" && isValidCallsPerMinute(parsed);
  const invalid = !valid;
  const isDefault = current === undefined;

  return (
    <div className="flex flex-wrap items-center gap-2 text-[10px]">
      <label className="flex items-center gap-1.5">
        <span className="text-content-tertiary">
          Rate limit (calls/min per user)
        </span>
        <input
          type="number"
          aria-label={label}
          min={MIN_CALLS_PER_MINUTE}
          max={MAX_CALLS_PER_MINUTE}
          value={draft}
          disabled={disabled}
          onChange={(event) => setDraft(event.target.value)}
          className={cn(
            "w-[90px] h-[20px] px-1.5 rounded border bg-background tabular-nums",
            invalid ? "border-destructive" : "border-border",
          )}
        />
        {isDefault && <span className="text-content-tertiary">default</span>}
      </label>
      <button
        type="button"
        disabled={disabled || !valid || parsed === current}
        onClick={() => onSet(parsed)}
        className={BUTTON}
      >
        Set
      </button>
      <button
        type="button"
        disabled={disabled || isDefault}
        onClick={onReset}
        className={BUTTON}
      >
        Use default
      </button>
      {invalid && (
        <span role="alert" className="text-destructive-text">
          Whole number, {MIN_CALLS_PER_MINUTE} to{" "}
          {MAX_CALLS_PER_MINUTE.toLocaleString()}.
        </span>
      )}
    </div>
  );
}

/** Inline result of a tool-control write: a stale revision or any other error. */
export function ToolControlWriteNote({ error }: { error: unknown }) {
  if (!error) return null;
  if (isRevisionConflict(error)) {
    return (
      <p role="status" className="text-[10px] text-warning-text">
        Tool control settings changed — try again.
      </p>
    );
  }
  return (
    <p role="alert" className="text-[10px] text-destructive-text">
      {apiErrorMessage(error)}
    </p>
  );
}

/** Compact "N/min" for a badge. */
export function limitBadge(value: number): string {
  return `limit ${value.toLocaleString()}/min`;
}

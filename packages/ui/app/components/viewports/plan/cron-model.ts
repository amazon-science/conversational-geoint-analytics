/**
 * Schedule model, cron translation, and schedule-time rendering.
 *
 * Analysts should never have to write cron to say "every weekday at 9". This is
 * the pure translation layer between a small set of shapes people actually ask
 * for and the cron string the backend stores, kept free of React so the parsing
 * and the round-trip are directly testable.
 *
 * Only the shapes below round-trip. Anything else (step values in odd places,
 * ranges, lists, `@reboot`) is CUSTOM: the editor shows the raw cron and hands
 * it through untouched rather than silently rewriting a schedule it doesn't
 * fully model — losing someone's real cron is far worse than making them use
 * the advanced field.
 */

import cronstrue from "cronstrue";

/**
 * A cron expression as plain English, falling back to the raw expression.
 *
 * The single owner of cronstrue for schedule display. (`data-object-detail`'s
 * `decodeCron` is deliberately separate — it passes `verbose: true` for
 * different output.)
 */
export function humanCron(cron: string): string {
  try {
    return cronstrue.toString(cron, { use24HourTimeFormat: true });
  } catch {
    return cron;
  }
}

/**
 * Validate the five-field cron dialect accepted by the script scheduler.
 *
 * `cronstrue` already owns the cron grammar used for display, including lists,
 * ranges, steps, and named months/weekdays. Keeping one parser avoids a second,
 * subtly different cron implementation in the UI. The explicit field-count
 * check prevents its optional seconds/year dialects from reaching the backend.
 */
export function cronValidationError(cron: string): string | null {
  const raw = cron.trim();
  if (!raw) return "Enter a cron expression";
  if (raw.split(/\s+/).length !== 5) {
    return "Use exactly five cron fields";
  }
  try {
    cronstrue.toString(raw, { use24HourTimeFormat: true });
    return null;
  } catch {
    return "Enter a valid cron expression";
  }
}

/** The frequency shapes the builder can express. */
export type Frequency =
  | "minutes"
  | "hourly"
  | "daily"
  | "weekdays"
  | "weekly"
  | "monthly"
  | "custom";

export interface ScheduleSpec {
  frequency: Frequency;
  /** For "minutes": the step (every N minutes). */
  everyMinutes?: number;
  /** Hour of day, 0-23 (daily/weekdays/weekly/monthly). */
  hour?: number;
  /** Minute of hour, 0-59 (hourly uses this as the offset). */
  minute?: number;
  /** Day of week, 0=Sunday..6=Saturday (weekly). */
  weekday?: number;
  /** Day of month, 1-31 (monthly). */
  monthDay?: number;
  /** Raw cron, preserved verbatim when frequency is "custom". */
  cron?: string;
}

export const WEEKDAY_LABELS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

/** Minute steps offered as presets — small enough to be safe, useful for demos. */
export const MINUTE_STEPS = [1, 2, 5, 10, 15, 30];

const pad = (n: number) => String(n).padStart(2, "0");

/** Format a spec's time-of-day as HH:MM for an <input type="time">. */
export function timeValue(spec: ScheduleSpec): string {
  return `${pad(spec.hour ?? 0)}:${pad(spec.minute ?? 0)}`;
}

/** Parse an HH:MM input value into {hour, minute}; ignores malformed input. */
export function parseTimeValue(
  value: string,
): { hour: number; minute: number } | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(value.trim());
  if (!m) return null;
  const hour = Number(m[1]);
  const minute = Number(m[2]);
  if (hour > 23 || minute > 59) return null;
  return { hour, minute };
}

/**
 * Build a 5-field cron from a spec.
 *
 * Returns null for a custom spec with no cron — the caller must not invent one.
 */
export function specToCron(spec: ScheduleSpec): string | null {
  const minute = spec.minute ?? 0;
  const hour = spec.hour ?? 0;
  switch (spec.frequency) {
    case "minutes": {
      const step = spec.everyMinutes ?? 5;
      // A step of 1 is "every minute" — `*/1` is legal but reads oddly.
      return step === 1 ? "* * * * *" : `*/${step} * * * *`;
    }
    case "hourly":
      return `${minute} * * * *`;
    case "daily":
      return `${minute} ${hour} * * *`;
    case "weekdays":
      return `${minute} ${hour} * * 1-5`;
    case "weekly":
      return `${minute} ${hour} * * ${spec.weekday ?? 1}`;
    case "monthly":
      return `${minute} ${hour} ${spec.monthDay ?? 1} * *`;
    case "custom":
      return spec.cron?.trim() ? spec.cron.trim() : null;
  }
}

/**
 * Recognize a cron string as one of the builder's shapes.
 *
 * Anything unrecognized comes back as `custom` carrying the original string, so
 * opening the editor on a hand-written cron never rewrites it.
 */
export function cronToSpec(cron: string | null | undefined): ScheduleSpec {
  const raw = (cron ?? "").trim();
  if (!raw) return { frequency: "daily", hour: 9, minute: 0 };

  const f = raw.split(/\s+/);
  if (f.length !== 5) return { frequency: "custom", cron: raw };
  const [min, hr, dom, mon, dow] = f;

  // Only plain integers are modelled; a range/list/step in these positions is
  // deliberately left to the advanced field.
  const int = (v: string): number | null =>
    /^\d+$/.test(v) ? Number(v) : null;

  const monthlyAny = mon === "*";
  if (!monthlyAny) return { frequency: "custom", cron: raw };

  // every N minutes
  const stepMatch = /^\*\/(\d+)$/.exec(min);
  if (stepMatch && hr === "*" && dom === "*" && dow === "*") {
    return { frequency: "minutes", everyMinutes: Number(stepMatch[1]) };
  }
  if (min === "*" && hr === "*" && dom === "*" && dow === "*") {
    return { frequency: "minutes", everyMinutes: 1 };
  }

  const m = int(min);
  if (m === null) return { frequency: "custom", cron: raw };

  // hourly at :MM
  if (hr === "*" && dom === "*" && dow === "*") {
    return { frequency: "hourly", minute: m };
  }

  const h = int(hr);
  if (h === null) return { frequency: "custom", cron: raw };

  // weekdays
  if (dom === "*" && dow === "1-5") {
    return { frequency: "weekdays", hour: h, minute: m };
  }
  // weekly on one day
  if (dom === "*") {
    const d = int(dow);
    if (d !== null && d <= 6) {
      return { frequency: "weekly", hour: h, minute: m, weekday: d };
    }
    if (dow === "*") return { frequency: "daily", hour: h, minute: m };
    return { frequency: "custom", cron: raw };
  }
  // monthly on a day-of-month
  if (dow === "*") {
    const dm = int(dom);
    if (dm !== null && dm >= 1 && dm <= 31) {
      return { frequency: "monthly", hour: h, minute: m, monthDay: dm };
    }
  }
  return { frequency: "custom", cron: raw };
}

/**
 * Plain-English description of a spec, for the confirmation line.
 *
 * Deliberately independent of `cronstrue`: it describes what the USER chose, so
 * the echo can't disagree with the control they just moved.
 */
export function describeSpec(spec: ScheduleSpec): string {
  const at = `at ${timeValue(spec)}`;
  switch (spec.frequency) {
    case "minutes": {
      const n = spec.everyMinutes ?? 5;
      return n === 1 ? "Every minute" : `Every ${n} minutes`;
    }
    case "hourly":
      return `Every hour at :${pad(spec.minute ?? 0)}`;
    case "daily":
      return `Every day ${at}`;
    case "weekdays":
      return `Every weekday (Mon–Fri) ${at}`;
    case "weekly":
      return `Every ${WEEKDAY_LABELS[spec.weekday ?? 1]} ${at}`;
    case "monthly": {
      const d = spec.monthDay ?? 1;
      return `Monthly on day ${d} ${at}`;
    }
    case "custom":
      return spec.cron?.trim() ? `Custom: ${spec.cron.trim()}` : "Custom";
  }
}

/**
 * The viewer's IANA timezone, falling back to UTC where Intl is unavailable.
 *
 * New schedules default to this so the cron and `next_run_at` describe the same
 * wall clock — see {@link formatInZone}.
 */
export function localTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/**
 * Sort key for "soonest next run first".
 *
 * A plan with no next run (unscheduled, or a cron the backend couldn't read)
 * sorts AFTER every scheduled one rather than jumping to the top as epoch 0.
 */
export function nextRunSortKey(nextRunAt: string | null | undefined): number {
  if (!nextRunAt) return Number.POSITIVE_INFINITY;
  const t = new Date(nextRunAt).getTime();
  return Number.isNaN(t) ? Number.POSITIVE_INFINITY : t;
}

/**
 * Compact "fires in" string, e.g. `in 47s`, `in 12h 20m`, `overdue`.
 *
 * `now` is injected so this is deterministic under test.
 */
export function relativeToNow(
  iso: string | null | undefined,
  now: number,
): string {
  if (!iso) return "—";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "—";
  const delta = t - now;
  // A scheduled run whose time has passed but hasn't fired yet reads as
  // "due" rather than a negative countdown.
  if (delta <= 0) return "due";
  const s = Math.round(delta / 1000);
  if (s < 60) return `in ${s}s`;
  const mins = Math.floor(s / 60);
  if (mins < 60) return `in ${mins}m`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `in ${hrs}h ${mins % 60}m`;
  const days = Math.floor(hrs / 24);
  return `in ${days}d ${hrs % 24}h`;
}

/**
 * Render an aware-UTC ISO timestamp in a named IANA zone, with the zone shown.
 *
 * The backend computes `next_run_at` as aware UTC. Printing it with a bare
 * `toLocaleString()` silently converts to the browser's zone, which read as a
 * contradiction next to a cron stored in UTC ("every day at 09:00" vs a next run
 * of 02:00). Naming the zone makes the conversion explicit instead of invisible.
 */
export function formatInZone(iso: string, timeZone: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  try {
    return `${d.toLocaleString(undefined, { timeZone })} (${timeZone})`;
  } catch {
    return `${d.toLocaleString()} (local)`;
  }
}

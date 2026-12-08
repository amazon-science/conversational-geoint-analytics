/**
 * Alert types — a monitor whose script declares its own state.
 *
 * Source of truth: src/entmoot/fangorn/entmoot/domain/models/alert.py. A monitor is a named
 * thing a script watches; the script decides whether the situation is bad and
 * declares it. There is deliberately no condition DSL, no subscription, and no
 * stored notification here — the notification feed is a derived view over these
 * monitors (see AlertSummary + the /alerts/feed endpoint).
 */

/**
 * A monitor's current state.
 *
 * `unknown` is the honest initial value: the monitor exists but its script has
 * not run yet — distinct from "checked and fine" (`ok`). The card colour is this
 * value; the UI never re-derives it.
 */
export type AlertState = "ok" | "alarm" | "unknown";

/** A named monitor as returned by GET /alerts/{id} — includes evidence. */
export interface Alert {
    id: string;
    workspace_id: string;
    name: string;
    description: string;
    script_id: string;
    state: AlertState;
    /** One-line headline the card shows. */
    reason: string;
    /** Evidence the script attached (counts, top rows) — the "why?" payload. */
    details: Record<string, unknown>;
    /** Datasets the judgement was made about — lineage entry points. */
    source_dataset_ids: string[];
    /** When the state last CHANGED (not last written). */
    state_changed_at: string | null;
    /** Execution id of the run that last declared state — key into lineage. */
    last_execution_id: string | null;
    last_run_at: string | null;
    created_at: string | null;
    updated_at: string | null;
}

/**
 * Lean monitor metadata — the shape of GET /alerts (the card grid) and
 * GET /alerts/feed (the notification feed). Omits `details`: evidence is fetched
 * only when a card is opened, so a poll of every monitor stays light.
 */
export interface AlertSummary {
    id: string;
    workspace_id: string;
    name: string;
    description: string;
    script_id: string;
    state: AlertState;
    reason: string;
    state_changed_at: string | null;
    last_run_at: string | null;
}

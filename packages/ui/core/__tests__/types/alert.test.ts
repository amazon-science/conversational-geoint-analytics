import { describe, it, expect } from "vitest";
import type { Alert, AlertState, AlertSummary } from "../../src/types/alert.js";

/**
 * Contract under test — src/types/alert.ts
 *
 * The module is compile-time only now: a monitor is declared-state data, not a
 * condition rule. There is no runtime export (the old `isAlert()` went away with
 * the workspace-object-vs-PG ambiguity — a monitor is always its own
 * `entmoot.alerts` row). These assertions exist so a shape drift from the entmoot
 * `Alert`/`AlertSummary` models breaks this file's typecheck.
 *
 * The important invariants encoded here:
 *   - `AlertState` is exactly ok | alarm | unknown (the card colour is this
 *     value; the UI never derives it).
 *   - `AlertSummary` (list/feed shape) omits the heavy `details`/
 *     `source_dataset_ids` — evidence is fetched only when a card is opened.
 */

describe("AlertState", () => {
    it("is exactly ok | alarm | unknown", () => {
        const states: AlertState[] = ["ok", "alarm", "unknown"];
        expect(states).toEqual(["ok", "alarm", "unknown"]);
    });
});

describe("Alert type contract (compile-time)", () => {
    it("carries declared state plus inline evidence and lineage entry points", () => {
        const alert: Alert = {
            id: "alert-1",
            workspace_id: "ws-1",
            name: "severe-quakes",
            description: "M6+ in the window",
            script_id: "script-1",
            state: "alarm",
            reason: "18 quakes at or above M6",
            details: { count: 18 },
            source_dataset_ids: ["ds-1"],
            state_changed_at: "2026-01-01T00:00:00Z",
            last_execution_id: "exec-1",
            last_run_at: "2026-01-01T00:00:00Z",
            created_at: "2026-01-01T00:00:00Z",
            updated_at: "2026-01-01T00:00:00Z",
        };
        expect(alert.state).toBe("alarm");
        expect(alert.details.count).toBe(18);
        expect(alert.source_dataset_ids).toEqual(["ds-1"]);
    });

    it("allows nullable timestamps for a never-run monitor", () => {
        const unknown: Alert = {
            id: "alert-2",
            workspace_id: "ws-1",
            name: "freshness",
            description: "",
            script_id: "script-2",
            state: "unknown",
            reason: "",
            details: {},
            source_dataset_ids: [],
            state_changed_at: null,
            last_execution_id: null,
            last_run_at: null,
            created_at: null,
            updated_at: null,
        };
        expect(unknown.state).toBe("unknown");
        expect(unknown.last_run_at).toBeNull();
    });
});

describe("AlertSummary type contract (compile-time)", () => {
    it("is the lean list/feed shape without the evidence payload", () => {
        const summary: AlertSummary = {
            id: "alert-1",
            workspace_id: "ws-1",
            name: "severe-quakes",
            description: "M6+ in the window",
            script_id: "script-1",
            state: "alarm",
            reason: "18 quakes at or above M6",
            state_changed_at: "2026-01-01T00:00:00Z",
            last_run_at: "2026-01-01T00:00:00Z",
        };
        // @ts-expect-error — the summary intentionally omits `details`.
        expect(summary.details).toBeUndefined();
        expect(summary.state).toBe("alarm");
    });
});

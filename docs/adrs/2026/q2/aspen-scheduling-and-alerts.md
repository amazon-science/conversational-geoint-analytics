# Aspen scheduling and alert system

> **Status:** Scheduling implemented; alerts superseded (2026-08 — see [scripts-alerts-to-entmoot](../q3/scripts-alerts-to-entmoot.md))
> **Component:** Heartwood, Entmoot, Roots (Aspen, Alerts), Infrastructure
> **Author:** Platform Team
> **Created:** 2026-04-23
> **Implemented:** 2026-04-27
> **Issues:** `upstream#134`, `upstream#137`, `upstream#139`

## Status

Phase 1 has been implemented. This design document is retained for historical context.

The **alert** half of this design — a server-side condition-evaluation engine
(`roots-alerts`, an `alert_rules`/`subscriptions`/`alert_events` schema, a Valkey
dispatch bus, `ChannelConfig` fan-out) — was later replaced by a declared-state
model in which a script declares its own monitor state via the `alerts` SDK
namespace. This ADR records the original design as decided; it is not updated to
reflect the replacement. The **scheduling** half remains current and authoritative.

## Summary of decisions

The original proposal presented three notification backend options. The team selected **Option 3 (Valkey Streams dispatch bus)** with the following modifications from MR review feedback:

| Original proposal | Final implementation | Rationale |
|-------------------|---------------------|-----------|
| Scheduler in roots (Aspen) | Scheduler in entmoot | Avoids roots→entmoot dependency; scheduler orchestrates entmoot work |
| Keycloak `client_credentials` for service identity | Warden delegation grants + `DelegatedRequestContext` | IdP-agnostic, user-scoped execution, observable/revocable grants (per Duncan's review) |
| Scheduler mints tokens at submission time | Worker resolves tokens just-in-time | Jobs may queue in Valkey; tokens minted at submission could expire before pickup |
| `ChannelConfig` discriminated union on parent field | Added `channel: Literal[...]` to each config model | Fixes broken Pydantic discriminator (per review) |
| Scheduler submits via `POST /executions` | Scheduler writes directly to Valkey stream | Same package (entmoot), no HTTP overhead, naturally scalable |

## Open questions (resolved)

1. **Condition evaluation location** — deferred to Phase 2. The hook will go in entmoot's worker after `_finalize()` in `_process_plan_job`.
2. **Workspace isolation** — SQL-level `WHERE workspace_id = $1` on all queries, matching the warden store pattern.
3. **Cooldown enforcement** — per-alert-rule in Phase 1. Per-subscription can be added later without schema changes.

## Phase 2 (planned)

- Alert evaluation hook in PlanExecutor (post-execution condition check)
- Configurable retry policies and exponential backoff for webhook delivery
- Dead-letter stream for messages exceeding `MAX_DELIVERY_COUNT`
- UI viewport for alert management (`upstream#141`)
- LLM-assisted condition building in `CreateAlert`

## References

- [Aspen plan execution design](aspen-plan-execution.md)
- Aspen plans concept

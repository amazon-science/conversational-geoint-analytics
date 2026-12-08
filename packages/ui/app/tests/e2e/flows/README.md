# UI flows

UX-level journey tests. Where the rest of the E2E suite asks *"does this
widget render?"*, a flow asks *"a user did a sequence of things — did the app
stay coherent?"*. They target the integration seam between the **agent** and
the **UI**, which is where bugs like *chat messages disappearing*, *map plots
not rendering*, *viewports being misnamed*, and *phantom viewports appearing*
actually live — and which no other test currently covers.

## How a flow is defined

A flow is a single `<name>.spec.ts`. It is the one source of truth — there is no
separate spec document to keep in sync. The journey reads top-to-bottom and
documents itself via `narrate.describeFlow(...)` at the top (the upfront banner
of intent + steps) and the inline assertions. See `agent-opens-map.spec.ts`.

(An earlier version kept a parallel `<name>.flow.md`; it was dropped because a
hand-synced doc just drifts from the executable. If non-coders ever need to
author flows, the right move is a loader that *parses* the md into the test —
making the md the source of truth — not a second copy alongside the spec.)

## The invariants

Most "did the app stay coherent" checks are **deterministic DOM facts**, not
judgment calls — see `_invariants.ts`. They encode the real contract:

- **messages persist** — once a message is on screen it stays on screen
- **viewports are stable** — required viewports stay present, none disappear, and
  no viewport appears beyond what the agent legitimately opened (vs. a baseline)
- **viewports are named correctly** — a viewport's header label is derived from
  its type (`map` → "Map", `chat` → "Chat"); a mismatch means a corrupted type
- **map actually rendered** — the map canvas is present with non-zero dimensions

### "Did it plot the data?" without an LLM

These are **regression** tests — "is the app working?" — not evals. The agent
is non-deterministic and can hallucinate (confidently describe data it never
plotted), so a string match on its answer proves nothing. The check is
deterministic instead: the map's `Layers (n)` control must increase (an
accepted dataset id reached map state), `data-map-rendered-layer-count` must
increase (that layer drew features), no `Map action skipped` toast may appear,
and no `/xylem/api/v1/datasets/<id>` lookup may fail (a fabricated id reached
the browser). Screenshots are attached to the report for diagnosis, not judged.

Flows must not call an LLM to grade the UI. Agent output quality belongs in the
eval harness (`packages/tests/eval/`).

## Adding a flow

1. Copy `agent-opens-map.spec.ts` to `<your-flow>.spec.ts`.
2. Update the `narrate.describeFlow(...)` banner and the steps; reuse the
   invariants in `_invariants.ts` and assert on outcomes the DOM exposes.
3. Run it against a live cluster (see below).

## Running

These need a **live cluster** (real agent, real data) — like the API agent
tests in `packages/tests/integration/capabilities/agent/`. They authenticate
via the shared `auth.setup.ts` (storageState), so no login code lives here.

```bash
cd packages/ui/app
# against local k3s
npm run test:e2e -- flows/
# against a deployed env
FANGORN_GATEWAY_URL=https://<env> npm run test:e2e -- flows/
```

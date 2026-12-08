---
name: ui-e2e-tests-guide
description: UI end-to-end test standards — drive the real app in a browser against a live cluster; green must mean a user's journey works.
---
# UI E2E Test Standards

Scope: `packages/ui/app/tests/e2e/`. These specs drive the **real UI in a real
browser** (Playwright) against a **live cluster** — real auth, real agent, real
data. They run under `npm run test:e2e`, never jest (`jest.config.js` sets
`testPathIgnorePatterns: ['<rootDir>/tests/e2e/']`). `playwright.config.ts`
defines the projects and their auth posture: `setup` mints the shared session
for `chromium`, `fuzz-setup` mints a separate one for `fuzz` (a random click on
"Sign out" deletes its session server-side), and `static`/`smoke` run
unauthenticated.

## Prime directive: green must mean "it works"

1. **No skips.** `_no-skip-reporter.ts` fails the whole run if any test ends
   `skipped`. The suite is unified: every assertion runs in every environment,
   parameterized on the active IdP. Make the precondition true (mint the
   workspace, resolve the IdP) instead of skipping.
2. **No anemic assertions.** "An element exists" passes while the feature is
   broken; assert the behavior a user sees (the message persisted, points are
   plotted, the header reads the right label). A non-zero canvas is
   `mapCanvasPresent` — DOM-only evidence, explicitly *not* "the map rendered
   data"; assert on the map's Layers control and
   `data-map-rendered-layer-count` for that.

Weakening an assertion or adding a skip re-opens a hole — diagnose the cause.

## Session handling

- **Seeding is the only session strategy.** `auth.setup.ts` POSTs
  `/api/auth/test-seed` with the `x-test-seed-secret` header, injects the signed
  cookie it returns, validates `GET /api/auth/get-session`, and writes the
  project's `metadata.storageState` (`playwright/.auth/user.json`, or
  `fuzz.json` for the fuzz session). Never write a login flow in a spec; the real
  OAuth round-trip is a test (`login-roundtrip.spec.ts`), not setup.
- The deployment needs `ENABLE_TEST_SEED=true` (or `FANGORN_LOCAL_DEV=true`); a
  **404** means it is disabled. Warden must also run with
  `WARDEN_TEST_SEED_ENABLED=true` (the chart renders it wherever the UI's test
  seed is on): without it Warden has no `PUT /user/{id}/seeded-role` route, and
  test-seed answers **500** `Failed to seed role: 404`. `TEST_SEED_SECRET` defaults to the committed
  local-cluster value, so `make dev` needs no extra env. Review and integ hold it
  in the `fangorn-test-seed-secret` Secret (projected from CDK's
  `fangorn-<env>-test-seed-secret`), which both the UI and CI read; export it
  from there for a manual run. A **401** means mismatch. `E2E_TEST_ROLE`
  (default `admin`) chooses the seeded role;
  `E2E_SESSION_STRATEGY=browser-login` routes setup through `_login.ts`'s
  Keycloak form driver — debug only, never in CI.
- Seeding lives in `_seed.ts` (`seedSession` / `injectSession`, used by
  `auth.setup.ts`). A spec that needs a second, non-admin user in the browser
  uses `analystContext(browser)`: the seeded analyst
  (`e2e-analyst@fangorn.test`), with no membership until the test adds one.
  Close the context when done. Check Warden directly with `listMembers` /
  `getWorkspace` rather than trusting the panel.
- Every `chromium` worker shares one seeded session, and any 401 in any page runs
  the app's session-expired flow, which signs that session out server-side for
  all of them. Opening a workspace the user can't read (e.g. one another worker
  just archived) is enough. Wait for the shell with `waitForAppShell` from
  `flows/_invariants.ts`: it fails in seconds when the browser lands on the IdP
  instead of timing out.
- Unauthenticated assertions use `test.use({ storageState: emptyStorageState })`
  from `_env.ts`, then re-arm with
  `test.use({ storageState: 'playwright/.auth/user.json' })` in a later describe.
- `_env.ts` is the single source of truth for the auth surface: resolve the IdP
  with `resolveIdp(request)` (detects from `GET /api/auth/providers`;
  `AUTH_PROVIDER` is a debug override only) and shape assertions with
  `idpProfile(idp)` / `wrongIdpUrlRe(idp)`. Specs must not read `AUTH_PROVIDER`
  directly and must not branch-and-skip per environment.

## Workspace lifecycle and driving the app

- **Always mint a workspace** via `enterWorkspace(page)` from
  `flows/_invariants.ts`. Never click an existing card: the shared review cluster
  accumulates workspaces the seeded user may not own, breaking owner-gated UI and
  making viewport waits nondeterministic.
- **Always clean up** — pass the returned id to `cleanupWorkspace(page, id)` in
  `afterEach`. On failure `EnterWorkspaceError.workspaceId` carries the minted id,
  so a failed entry still gets archived.
- Entering from `beforeEach` requires
  `test.describe.configure({ timeout: ENTER_WORKSPACE_TIMEOUT_MS })` — the 60s
  global default cannot absorb one cold entry.
- Use the app's stable data attributes, scoped to the element carrying the signal.
  Viewport labels assert against the header bar (`[class*="group/header"]`), not
  the whole viewport subtree — content text would otherwise false-pass; mirror
  labels from `VIEWPORT_LABELS`.
- Click the real affordance; don't shortcut state the user can't reach. A fresh
  chat viewport renders its list state with no input — use
  `openChatInput(page, 'chat')`. The workspace loads a preset: assert *required*
  viewports (`viewportsPresent`) and *stability* (`viewportsStable`, with ids the
  agent legitimately opened), never an exact viewport set.
- Wait on terminal UI signals, not text stability or sleeps:
  `waitForAssistantResponseComplete` / `waitForAssistantAnswer` (the assistant
  action bar's Copy button is the authoritative completion signal). Pass
  `afterAssistantMessageId` when a follow-up or regeneration could match the prior
  turn. `messagesAreMonotonic` polls, because a reload rehydrates asynchronously.
- The agent's wording, tool choice, point count, and map styling vary per run —
  assert *whether* the outcome happened, never an exact string or count.
- When the behavior under test is the **client pipeline** (submit → stream →
  `handleStreamingEvent`) rather than the agent, script the stream with
  `mockExecution` / `bracketEvents` from `_mock-execution.ts`: the chat session is
  still created for real, only the SSE events are fake. Never mock to dodge a real
  agent failure.

## Flow tests

`flows/` holds multi-step journeys across the agent/UI seam. They use the
deterministic DOM invariants in `flows/_invariants.ts` and narrate with
`narrate.describeFlow` / `turn` / `observed` from `flows/_narrate.ts`. **No
LLM-as-judge in e2e**: the agent's answer is never graded; the flow asserts on
outcomes the DOM exposes (layer counts, persisted messages, absent error
toasts, no failed dataset lookups). Agent output quality belongs in the eval
harness (`packages/tests/eval/`). Read `flows/README.md` first.

Make failures legible: capture `console` errors and `pageerror`, record failed
requests, and attach screenshots and the agent answer via `testInfo.attach`.

## Runner regime and running

One regime everywhere (retries, timeouts, `trace`/`video`/`screenshot` policy, and the
project list are defined in `playwright.config.ts` — that file is the source of truth, not
this doc). The invariants that matter: do **not** add `isCI` branching (`forbidOnly` is the
only one) — it masks timing bugs that then only reproduce in CI; worker count is
resource-parameterized by `resolveWorkers()` (`PLAYWRIGHT_WORKERS` → `KUBERNETES_CPU_LIMIT`
→ Playwright's host-core default); fix flakes at the harness or the app, never with
`allow_failure` or a skip.

Needs a live cluster (real agent + data). Base URL resolves as
`PLAYWRIGHT_BASE_URL` → `FANGORN_GATEWAY_URL` → `http://localhost:3000`; the
`test:e2e*` scripts cover headed/debug/fuzz runs (`FUZZ_SEED=<n>` reproduces
one). In CI this ran as a blocking job against the review
environment on merge requests and the integ environment on mainline, after deploy.
`make visual` greps `@visual`, but no `@visual` specs exist yet, so it currently
selects none.

The `fuzz` project (`tests/e2e/fuzz/`) drives seeded random actions and hostile
payloads through the app, with a 300s per-test timeout. `FUZZ_ACTIONS` sets the
action count (defaults: 100 in `fuzz.spec.ts`, 150 in `workspace-fuzz.spec.ts`);
an unset `FUZZ_SEED` means a time-based seed, and the report prints the
reproducing seed. A bare `playwright test` (including CI's) runs the fuzz project
too, so each run fuzzes with a fresh seed; `make fuzz` / `npm run test:e2e:fuzz`
run it alone.

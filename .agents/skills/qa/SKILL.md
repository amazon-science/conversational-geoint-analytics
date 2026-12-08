---
name: qa
description: Run staged QA pipeline with auto-diagnosis and fix loops
---

Run the Fangorn QA pipeline in stages. Stop and diagnose on any failure before proceeding to the next stage.

## Context

Changed packages since last commit:
!`git diff --name-only HEAD 2>/dev/null | grep '^src/' | cut -d'/' -f2 | sort -u || echo "(no uncommitted changes)"`

Recent commits on this branch:
!`git log --oneline -5 2>/dev/null`

## Stage 1: Static analysis and unit tests

Run in parallel:

```bash
uv run ruff check .
```

```bash
uv run pytest src/ -x -q
```

If ruff fails: run `uv run ruff check . --fix && uv run ruff format .` then re-check.
If unit tests fail: read the traceback, fix the code, re-run only the failing test file to verify, then re-run the full unit suite.

Do NOT proceed to Stage 2 until Stage 1 is fully green.

## Stage 2: Canary tests

```bash
uv run pytest packages/tests/integration/canary/ -v -m canary -x 2>&1
```

If canary fails, diagnose before attempting any fix:

1. Check pod status: `kubectl get pods -n fangorn-platform --no-headers`
2. Check logs for the failing service: `kubectl logs deployment/<service> -n fangorn-platform --tail=50`
3. Classify the failure:
   - **INFRA** (pod not running, OOMKilled, CrashLoopBackOff): Stop and report. Tell me to run `make dev-platform` or the specific remediation.
   - **CONFIG** (wrong endpoint, missing registration): Stop and report what needs to change.
   - **FLAKY** (timeout, connection reset): Retry the canary suite once.

Do NOT proceed to Stage 3 until canary is green.

## Stage 3: Component tests

Based on the changed packages above, run ONLY the relevant component test directories. Map packages to test dirs:

- `entmoot` changes → `packages/tests/integration/components/entmoot/`
- `xylem` changes → `packages/tests/integration/components/xylem/`
- `roots` changes → `packages/tests/integration/components/roots/`
- `warden` changes → `packages/tests/integration/components/warden/`

```bash
uv run pytest packages/tests/integration/components/<relevant>/ -v -m component -x 2>&1
```

If no packages changed under `src/`, run all component tests.

On failure:
1. Read the full traceback
2. Check service logs: `kubectl logs deployment/<service> -n fangorn-platform --tail=100`
3. If it's a code bug: fix it, re-run ONLY the failing test to verify, then re-run the component suite
4. If it's infra: stop and report
5. If it's flaky: retry the single failing test once

## Stage 4: Capability tests

```bash
uv run pytest packages/tests/integration/capabilities/ -v -m "capability and not nightly" -x 2>&1
```

Same diagnosis and fix pattern as Stage 3.

## Stage 5: Eval smoke (LLM, live agent)

A single-pass agent eval — one run per scenario, too few to score agent quality
(that needs many runs + a baseline, which is the scheduled eval sweep's job). The
`smoke`-tagged golden scenarios run against the builtin `chat` agent, gated on
ATTEMPT (`--require-attempt`): the run completed, returned an answer, and (when
`requires_tools`) routed a tool call. Judge-free by design, so it can't flake on
a noisy single-run score. This is the closest
automated proxy for "a Fangorn member can use the UI to get plausible results,"
so it runs last and gates the final report. (The judged golden /
spatial_regression sweep is scored distributionally in the scheduled eval sweep, not here.)

Requires the entmoot worker + Bedrock credentials to be live. If AWS creds are
expired, this fails wholesale with `ExpiredToken`/`AccessDenied` — that's INFRA,
not a code bug (run `make refresh-creds` and retry the stage).

```bash
uv run python -m packages.tests.eval.harness run \
  --all --tag smoke --model sonnet-5.5 --mode chat --live --judge llm --require-attempt
```

The harness resolves its workspace from the principal, so no `FANGORN_WORKSPACE_ID`
is needed. If `SKIP_LLM_TESTS` is set, unset it for this stage.

On failure, before any fix:
1. Read the attempt-gate reason from the harness output (`errored: …`,
   `produced no answer`, or `requires_tools but called no tool`) — it names the
   scenario and why it wasn't genuinely attempted.
2. Check worker + gateway logs: `kubectl logs deployment/fangorn-entmoot-worker -n fangorn-platform --tail=100` and `make logs-xylem`.
3. Classify:
   - **INFRA** (expired creds, worker not running, Bedrock throttle): stop and report the remediation — do not "fix" test code.
   - **CODE** (agent produced no answer, or routed no tool when one was required): a real plausible-results regression. Diagnose the executor/gateway path; fix the code, not the scenario.
   - **FLAKY** (transient 5xx, one-off timeout): re-run the stage once.

## Guardrails

- Do not retry any single test more than once for flakiness.
- Do not apply more than 3 code fixes total. If you're in a fix loop, stop and report.
- Do not skip or ignore failing tests, and never relax the attempt gate (e.g. dropping `--require-attempt`) to make the eval smoke pass.
- Always re-run from Stage 1 if you changed application code (not test code). Stage 5 (the eval smoke) is slow, so re-run only it to confirm after a fix.

## Final report

After all stages complete (or you hit a blocker), summarize:

- **Stage results**: Which stages passed/failed (including the Stage 5 eval-smoke attempt-gate result)
- **Fixes applied**: List each code change you made (file, what changed, why)
- **Blockers**: Anything that needs my attention
- **Remaining risk**: Any tests you couldn't run or areas not covered

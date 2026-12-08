---
name: script-authoring
description: >-
  Turn work into a reusable, schedulable script — YOU write the Python, then
  persist it with scripts.write, run it with scripts.invoke, and (optionally)
  put it on a cron with scripts.schedule. Activate ONCE per conversation, when
  the user first asks to save an analysis for reuse, make something repeatable,
  schedule recurring analysis, or "build a plan / pipeline / workflow" — these
  instructions stay in context for the rest of the session, so do NOT re-activate
  on a follow-up turn about the same script. YOU author the code (the
  same SDK calls you already run in execute_python); scripts.* only persists,
  runs, and schedules it — it does NOT generate anything.
license: Apache-2.0
metadata:
  sdk-scopes: scripts
---

# Authoring reusable scripts

**THE non-negotiable: this task ends with `scripts.write` + (if asked)
`scripts.schedule`. Getting there is the goal — everything else is in service of
it.** The #1 failure is exploring source after source, hitting a dead end, and
never writing the script. Do NOT let that happen: as soon as you have ONE working
path to the core result, write the script. A broken/flaky source is a signal to
**narrow scope and ship** (drop that leg, script what works), never to keep
probing. If you've made ~a dozen exploratory tool calls and haven't written a
script yet, stop exploring and write it now with what you have — a dry-run
failure will tell you precisely what to fix, far cheaper than more probing. A
narrower script that RUNS beats a perfect one you never saved.

**Do NOT prototype the whole pipeline interactively.** Once a step's SQL/tool
call has run ONCE and returned sensible rows, it is verified — put it straight
into the script body. Do NOT keep alternating `RunSQLQuery`/`analytics.sql` →
`PreviewDataset` to refine and re-preview each intermediate; that loop is the
top time-sink and never converges. You do not need to see every intermediate —
assemble the verified steps into the script and let `scripts.invoke` run the
whole thing end-to-end. Preview an intermediate only when its shape genuinely
blocks writing the next line.

**First working source wins — stop shopping.** The moment a source returns data
for what you need, commit to it and move on. Do NOT then check alternative
sources "to compare," probe a fallback you don't need, or re-inspect a schema
you've already seen — that is the single biggest efficiency drain on these tasks
(the judge penalizes it directly). One schema check per dataset, one fetch per
source, then write. Only look at a second source if the first genuinely failed
or genuinely lacks a field the task requires.

A script is just the Python you already write in `execute_python`, **saved so it
can run again** — later, on a schedule, or on fresh data. You author it; the
`scripts.*` verbs only persist it (`scripts.write`), run a saved one
(`scripts.invoke`), and attach a cron (`scripts.schedule`). None generate code —
the code is *yours*, grounded in the SDK calls you already verified. No second
model re-derives your work, so nothing is re-guessed or lost.

## Write code, not steps

A script is **code**, so it expresses the whole workflow directly — cheaper and
more reliable than describing steps for something else to wire together:

- **Control flow is native.** `if`/`for`/`while`/`try` are just Python — write
  the branch/loop/retry, don't encode it as data for an interpreter. Complex
  logic (threshold alerts, loop over regions, skip on empty) is trivial in code
  and awkward-to-impossible as a static DAG.
- **Stdlib is there** (`datetime`, `statistics`, `json`, `traceback`, …) — use
  it instead of extra tool calls.
- **Data flows as variables** — a call's result is a handle you pass to the next
  (`df = data.sources.x(...); df.sql(f"... FROM {df.table_name}")`); no wiring.
- **One cell can do MANY SDK calls** — that's the point of code execution and the
  main speed lever. Call, read the result, branch, call again — all in one cell,
  no model round-trip between calls. Each `execute_python` cell IS a round-trip,
  so fewer cells = faster. Only split when you truly can't know the next step
  without seeing this cell's output. Fetch + inspect + verify in ONE cell.

## When NOT to write a script

Only for work the user wants to **keep and re-run** (a repeatable analysis,
pipeline, scheduled report). NOT for a one-off answer (answer in chat),
exploration you're still iterating on (save once it works), or code you haven't
run. When in doubt, just do the work and answer — a broken saved script is worse
than none.

## Two authoring modes — freeze is the default

**Freeze (default, primary) — "turn what we just did into a repeatable script."**
The conversation already contains analysis you ran and the user liked; now they
want it captured (often to tweak and schedule). Your prior `execute_python` cells
are right here in the conversation — **scroll back, read the exact code you ran,
and lift it.** Freezing is *copying that verified code*, in order — NOT
re-deriving it from memory or re-imagining a cleaner version (that reintroduces
the guessing freeze exists to avoid). Stitch the cells that produced the result
into one body, drop the dead exploration, parameterize what should vary
(`$params.<name>`), apply any change the user asked for, and `scripts.write` it.
It's deterministic because it *is* the code that already succeeded. Don't
silently "improve" the logic — make exactly the requested change, else preserve
what ran.

**Keep the handle `scripts.write` returns, and EDIT through it.** Bind it:
`mon = scripts.write("wildfire-watch", code)`. Any later change — this turn or a
later one — is `scripts.update(mon, "wildfire-watch", new_code)`, which keeps the
same id, schedule and run history. Your `execute_python` variables persist across
turns of a conversation, so `mon` is still there next turn; reuse it rather than
re-deriving the script. This is the robust way to avoid the orphan trap: editing
through the handle can't create a second card even if you rename the monitor.

Do NOT re-`scripts.write` a script you already saved to edit it — `write` mints a
NEW id every time, so a second `write` creates a second card and strands the
schedule and run history on the first; the version the user sees in the viewport
is then not the one that runs. `scripts.update(mon, ...)` reuses the id, so the
edit lands in place. (As a backstop the server treats a write whose *name*
matches an existing script as an update of it, so a same-named re-save won't
duplicate — but don't lean on that across a rename; use the handle.) If you've lost the handle
(e.g. a fresh session), `scripts.list(name=...)` to find it, then `update`.

Authoring SEVERAL scripts in one session is fine and needs nothing special: give
each its own name and each `scripts.write` returns its own handle. Distinct names
are distinct scripts — `write` never silently edits a previous one.

**Author-first (secondary) — "build me a plan" with no prior run.** Cold request,
or the task needs logic the conversation doesn't contain. Author from scratch —
more expressive, not automatically proven, so you MUST verify (below) before
saving.

## Producing the script is the objective — don't get lost exploring

Above all, this task ends with a saved (and if asked, scheduled) script. The
failure mode on a hard, multi-source task is exploring turn after turn and never
committing to `scripts.write` — context compounds and the run never finishes.

- **The moment you *can* write the script, write it.** Once each piece has worked
  once (fetch returned rows, you know the columns, the transform ran), assemble
  and `scripts.write`. A script handling the common case beats endless probing.
- **The `scripts.invoke` dry-run IS your end-to-end check** — don't do a full
  manual dry-run first *and* a scripts.invoke; that's the same work twice. Author
  from what you know, let the dry-run surface any gap (it returns a real
  traceback), fix that one line, re-save.
- **Verify each piece ONCE** — don't re-`preview`/re-`schema` a dataset you've
  seen; you have the columns, reference them. Re-inspection is the top time-sink.
- **Don't over-shop for a data source.** If several could work, pick one that
  returned data and build; note the choice. (If the right source is genuinely
  ambiguous and materially changes the result, a one-line clarifying question is
  fine — but prefer a sensible default and ship.)
- **A broken/erroring source is a dead end — abandon it fast, don't spiral.** If a
  source errors twice (400s, empty, schema mismatch), STOP retrying it: drop it
  and use a working alternative, or narrow the script's scope to what works
  (e.g. skip the weather-correlation leg and ship the earthquake pull). Two
  failed attempts on the same source is your signal to route around it, not to
  keep probing — burning the whole turn on one flaky source and never writing the
  script is the worst outcome. Shipping a slightly narrower script that RUNS beats
  a perfect one you never saved.
- **When the ONLY source the task needs is broken, still WRITE AND SAVE the
  script — do not decline.** The script's logic (the SDK calls, the alert
  alarm/ok branch, the schedule) is correct and independent of whether the live
  fetch happens to work this minute; a transient source outage is not a reason to
  withhold the deliverable. Save it with `scripts.write` and say plainly that the
  dry-run currently fails because the source is erroring but the script is sound
  and will run once the source recovers (that is exactly what a scheduled monitor
  is for). Declining to save because the source is down — after you already know
  what the script should be — is the #1 way these tasks fail: the user asked for a
  saved monitor and got a diagnosis instead. Write it, then report the source
  status.
- **Empty/edge results are ANSWERS, not blockers** — handle them in the script
  (`if not rows: ...`) and move on; don't keep probing for non-empty data.

## Verify before you save (and before you schedule)

Never save or schedule code you haven't run to success:

1. **Run the body in `execute_python`** with real inputs, fetch+inspect in the
   SAME cell. Freeze already ran; author-first, run it now. Fix errors and re-run
   — don't save failing code.
2. **`scripts.write`**, then **`scripts.invoke`** once — a dry-run confirming the
   *persisted* script runs end-to-end (scheduling code that was never invoked as
   a unit is how silent 3am failures happen). The run comes back as a handle:
   branch on `run.ok` / `run.failed`; `run.output_summary` is what the script
   PRINTED — that is the run's answer, so report it from there. A long
   output keeps its start and its END with `[truncated: N of M chars]` between
   — the last line (the answer) is never the part that is cut; `run.error` is
   bounded the same way, so its last line is the exception. Don't re-query the
   output dataset (or re-read the run object) to recover a number the script
   already printed; you are holding it. Don't string-index the result.
3. **On a `run.failed`: FIX, then re-verify — never re-save the same code.**
   `run.error` is the real traceback. This is a code bug; SaveScript is not a
   retry button, so re-saving byte-identical code just fails again. Do this, in
   order: (a) go BACK to `execute_python` and run the corrected line there until
   it works — the sandbox gives you the same self-healing hints the script run
   did, so it's the cheapest place to fix; (b) only once it runs clean
   interactively, `scripts.write` the corrected code and `scripts.invoke` again.
   Many errors self-heal in one step: an `AttributeError: 'WorkspaceObject' has
   no attribute 'X'. Did you mean: Y?` means use `Y` (e.g. `.size`, not
   `.row_count`) — apply the suggestion, don't guess again. If two dry-runs fail
   the same way, STOP re-saving and fix the code in `execute_python` first.
4. **`scripts.schedule`** only after a green dry-run — the returned handle's
   `.cron` / `.enabled` confirm what was set.

(Optional: `scripts.check(code, params=)` is a cheap, side-effect-free pre-flight
— confirms the body parses and every `$params.<name>` is provided. It does NOT
run the code, so it won't catch runtime errors.)

## `$params` and no baked-in values

The `code` you pass to `scripts.write` runs LATER, in a **fresh sandbox** — not
in this turn. So:

- **A value only in your current turn must NOT be interpolated into the code at
  author time.** `code=f"... '{raw.table_name}'"` bakes *this turn's* value into
  the saved text → stale/blank literal at run time → fail (the #1 dry-run
  failure). Instead recompute it inside the body, or lift it to `$params.<name>`.
  A plain (non-f) or triple-quoted string is the safe default; the only thing
  substituted is `$params.<name>`. Rule: a name defined in *this* conversation
  but not *inside* the script isn't visible to it.
- **Pin the inputs.** A scheduled script's "latest" is a moving target — bind
  concrete dataset ids/versions, or make "newest each run" an explicit param the
  body resolves; never leave it an accident.
- **Same SDK as this chat** — SDK calls return the same chainable handles
  (`.sql(...)`, `.head()`, `.table_name`), so write the body as you would here;
  don't defensively treat results as raw dicts.

## Output & flow

A script's outputs are the **workspace datasets it persists** while it runs (any
`analytics.sql`/`data.sources.*`/`geo.*`/`.save()` call) — captured
automatically; there's no "return value", so persist what matters (don't rely on
a trailing bare expression). `scripts.invoke` reports the datasets produced.

Happy path: do the work in `execute_python` → assemble as one block (verified
calls in order, native control flow, `$params` for what varies, drop dead
exploration) → `scripts.write` → `scripts.invoke` (dry-run, confirm output) →
`scripts.schedule` if recurring → 1–3 sentence chat summary (what it does, its
handle, the schedule). Don't paste the whole script back.

**Clean up failures:** if a script can't be made to run, delete the broken saved
script and any schedule, and say so — never leave a duplicate or a failing cron.

**Alerting:** a script raises alerts by DECLARING its own state in the body, via
the `alerts` SDK namespace — the script already holds the rows and knows whether
the situation is bad, so it says so directly. There is no separate rule to
create, no condition DSL, and no output dataset to persist just so something can
re-check it. Write the decision as Python:

```python
quakes = data.sources.usgs_seismic_data(where=f"mag >= 6 AND hoursOld <= {$params.hours}")
n = int(quakes.sql(f"SELECT COUNT(*) c FROM {quakes.table_name}").head()["c"][0])
if n > 0:
    alerts.alarm("severe-quakes",
                 reason=f"{n} quakes at or above M6 in the window",
                 details={"count": n}, sources=[quakes])
else:
    alerts.ok("severe-quakes", reason="nothing at or above M6")
```

- `alerts.alarm(name, reason=, details=, sources=)` — the situation is bad; the
  monitor turns red and enters the user's feed. `alerts.ok(name, ...)` — checked
  and fine; a recovered monitor turns green and clears the feed. `alerts.set(
  name, state, ...)` when the state is already a variable. `alerts.clear(name)`
  — retire a monitor the script no longer watches (removes the card entirely;
  distinct from `ok`, which keeps a green card). `alerts.get(name=None, script=)` reads
  the stored state back; `scripts.get` / `scripts.list` show `schedule_consecutive_failures`,
  `schedule_suspended_at` and `schedule_suspend_reason` — check them before trusting a
  schedule is healthy. All by the SDK namespace — never
  `tools.call("roots-alerts_...")` (that server is gone).
- The monitor `name` is stable across runs — same name = same card. You never
  pass a script id: the runtime binds it, and (importantly) in THIS chat there is
  no saved script yet, so `alerts.alarm(...)` here just PREVIEWS
  (`.persisted == False`) and records for real only once the code runs as a saved
  script. So you can test the call inline safely.
- Name the monitor for the THING it watches, never for the current threshold or
  value. `"after-hours-activity"`, not `"after-3pm"`; `"quake-severity"`, not
  `"quakes-above-m6"`. The threshold belongs in the code and the `reason=`, not
  the name — because the name is the card's stable identity and the value is
  exactly what the user will later change.
- UPDATING an existing monitor keeps the SAME name — you are editing the script's
  logic (e.g. the cutoff from 3pm to 4pm), and the same name means the one card
  just transitions. This is the common case and it needs no cleanup. **But if an
  update forces the name to change** (you renamed it, or an earlier version used a
  value-based name like `"after-3pm"`), the old name is now ORPHANED: nothing
  declares it anymore, so its stale card lingers forever. You MUST
  `alerts.clear("<old-name>")` for the previous name in the same edit — do this
  proactively whenever you change a monitor's name, without waiting to be asked.
  (This is why the rule above matters: a value-free name almost never has to
  change, so it almost never orphans.)
- Put the alarm/ok branch INSIDE the script body so it re-evaluates every
  scheduled run. Declaring the same alarm every run notifies once (on the
  transition), not every run — there is no cooldown to tune.
- ONE script can drive MANY monitors — the identity is the `name`, not the
  script. To watch N things independently (5 vessels, each with its own red/green
  card and its own dismissal), loop and give each a stable per-object name:

  ```python
  for v in fleet:  # the objects this run is watching
      name = f"dark-vessel-{v.mmsi}"  # stable per object, same every run
      if v.hours_dark > 4:
          alerts.alarm(
              name,
              reason=f"{v.name} dark {v.hours_dark:.0f}h",
              details={"last_seen": v.last_ts},
              sources=[positions],
          )
      else:
          alerts.ok(name, reason=f"{v.name} reporting")  # REQUIRED, see below
  ```

  Prefer instead ONE monitor whose reason names the bad objects
  (`alerts.alarm("fleet-dark-watch", reason=f"{len(dark)} dark: ...")`) when the
  user wants a single "is anything wrong?" indicator rather than a card each.
- Per-object monitors have one sharp edge: transition tracking keys on the name,
  so a name you STOP declaring is not "recovered" — its card freezes at its last
  state. On the healthy branch declare `alerts.ok(name)` (not skip), and when an
  object leaves the watch set entirely call `alerts.clear(name)`. The loop above
  is correct because every non-dark vessel still gets an `ok` each run.

No cleanup step for the whole script: a monitor exists only while its script
declares it, so removing the `alerts.*` call (or the script) removes the monitor
on the next run. (The per-object caveat above is the exception — a name dropped
from a still-running loop needs an explicit `ok`/`clear`, since the script itself
keeps running.)

## Example — freeze what just worked

# Column names below (mag, place) are illustrative — ALWAYS use the source's
# REAL columns, which you confirmed by inspecting the handle first. Don't guess
# (e.g. this source's field is `mag`, not `magnitude`).

```python
# You ran this earlier and it worked. A SQL result is a dataset HANDLE; for a
# single input the fluent handle.sql() is simplest — FROM the real table_name.
quakes = data.sources.usgs_seismic_data(where="mag > 4.0 AND hoursOld <= 720")
by_place = quakes.sql(
    f"SELECT place, COUNT(*) n, AVG(mag) avg_mag "
    f"FROM {quakes.table_name} GROUP BY place ORDER BY n DESC"
)
print(by_place.head())  # .head() → DataFrame; verified rows came back

# Freeze it: SAME calls, window lifted to $params.hours (reference it that
# way, NOT a bare `hours` — that's a NameError at run time; the body re-fetches
# inside itself, nothing from this turn is captured). The window is a where= on
# the source's own time column: a keyword the source does not declare raises.
script = scripts.write(
    "weekly-quake-summary",
    code="""
quakes = data.sources.usgs_seismic_data(where=f"mag > 4.0 AND hoursOld <= {$params.hours}")
by_place = quakes.sql(
    f"SELECT place, COUNT(*) n, AVG(mag) avg_mag "
    f"FROM {quakes.table_name} GROUP BY place ORDER BY n DESC"
)   # the SQL result is a persisted dataset — that IS the script's output
""",
    params={"hours": 168},
    description="Weekly M>4.0 earthquakes by place",
)
scripts.invoke(script)  # dry-run the SAVED script before the cron
scripts.schedule(script, cron="0 6 * * 1")  # green → Monday 06:00 UTC
```

## Example — complex workflow (loop + conditional + stdlib)

Where a script beats a step-by-step plan: the logic lives in the code. One block,
one save, one dry-run.

# Again: `mag` is this source's real field — verify columns before you build.

```python
script = scripts.write(
    "daily-quake-severity-bands",
    code="""
from datetime import datetime, timezone
bands = $params.bands                  # e.g. [4.5, 5.5, 6.5] — min magnitudes
kept = []                              # collect real dataset handles, not values
for floor in bands:
    try:
        quakes = data.sources.usgs_seismic_data(
            where=f"mag >= {floor} AND hoursOld <= {$params.hours}",
        )
    except Exception as e:
        print(f"skip band {floor}: {e}")   # one bad band doesn't kill the run
        continue
    counted = quakes.sql(f"SELECT COUNT(*) n FROM {quakes.table_name}")
    if int(counted.head()["n"][0]) >= $params.min_events:   # non-trivial bands only
        kept.append(quakes)
if kept:                               # union kept bands into one output dataset
    union = " UNION ALL ".join(f"SELECT * FROM {h.table_name}" for h in kept)
    analytics.sql(tables=kept, query=union, title="active-severity-bands-latest")
print(f"{len(kept)} band(s) as of {datetime.now(timezone.utc).isoformat()}")
""",
    params={"hours": 24, "bands": [4.5, 5.5, 6.5], "min_events": 3},
    description="Daily quake counts across magnitude bands, flagging active ones",
)
scripts.invoke(script)
scripts.schedule(script, cron="0 6 * * *")
```

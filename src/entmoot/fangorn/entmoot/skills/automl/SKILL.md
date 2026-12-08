---
name: automl
description: >-
  Ship a reusable, callable ML/compute capability — a deployed model or a
  deterministic computation registered as a named tool any agent or script can
  invoke — by handing the build to a model-builder subagent and following it with
  builds.status(). TWO kinds: (A) a NEW model trained from labelled examples, or
  (B) a DETERMINISTIC computation (FFT/spectral, a covariance or Mahalanobis
  scorer, z-score detectors, geometric/temporal transforms) shipped as code with
  NO training. Activate whenever the user wants a reusable / deployed / callable
  capability or endpoint — INCLUDING a purely deterministic one ("ship / deploy /
  make me a reusable X capability", even when they say "no training needed"):
  that IS kind B, not a reason to skip this skill. Do NOT activate for a
  ONE-OFF ANSWER — if the user just wants the number or result now, compute it
  inline and answer; an existing capability in dir(capabilities), a SQL aggregate,
  a threshold or rule you can write directly, or the spatial-analytics skill (for where entities go, concentrate, dwell, or deviate)
  usually wins, and training a NEW model (kind A) is a LAST RESORT you must rule
  those out for first. The test is deploy-a-reusable-tool (activate) versus
  answer-this-once (do not). Activate ONCE per conversation; these instructions
  stay in context for the rest of the session.
license: Apache-2.0
metadata:
  sdk-scopes: builds
  lead-only: "true"
---

# Delivering a model capability

## Before anything: are you sure you need to train?

Training is the most expensive thing you can do here. It provisions a Kubernetes
Job, then a KServe pod that stays up. Work through this list first and say in
chat which one you ruled out and why:

1. **Does the capability already exist?** `dir(capabilities)` lists every
   deployed model this workspace can call; `help(capabilities.<name>)` shows its
   fields. If one fits, invoke it — do not train a second.
2. **Is the question actually a query?** Counts, rates, rankings, group
   comparisons, "how many / which / where most" are `analytics.sql`, not a model.
3. **Is there a tested primitive?** The training and serving runtimes carry a
   library of prebuilt geospatial techniques (scoring, stats, signal, features,
   movement, density, prediction, network, spatial, cells, schema). Anomaly
   scoring, kinematics, distribution comparison and non-parametric trajectory
   prediction are already implemented there, so a capability built on one is a
   kind B compute build and needs no training. The model-builder has the full
   list.
4. **Would a rule do?** A threshold, a z-score, a ratio the user can read and
   argue with beats an opaque model — and is often what they actually wanted.
5. **Is it a spatial/temporal movement question?** Activate **spatial-analytics**
   instead. Where entities concentrate, what routes they take, dwell, cycles,
   where one is heading next: all covered there without a model.

Train only when the target is genuinely **learned from labelled examples** and no
closed-form rule reproduces it — and there are enough labelled rows to learn
from. If you are unsure whether the data supports a model, profile it with
`analytics.sql` first and say so rather than building on hope.

If you decide against training, say so plainly — then serve the request the
cheaper way, which depends on what was asked. If the user wants a **reusable /
deployed capability**, ship it without a model: a **compute** build, where the
model-builder deploys code and trains nothing. If they only wanted an **answer
now**, compute it inline and answer. Either is a success, not a refusal —
deciding against *training* is not deciding against *deploying*.

## How a build works

You do not train, deploy or register anything yourself. You spawn a
**model-builder** worker. It inspects the data, designs ONE build and submits it
with `automl.submit`, then returns. The platform trains the model, checks it
beats random guessing, deploys it and registers the capability, with no further
model calls. You follow that build with `builds.status()` and report what it
produced.

A trained model whose training wrote its held-out rows is registered as a
**candidate** first: the platform scores the deployed endpoint on those rows,
then **publishes** it, which makes it the version callers get. Until then the
current version keeps serving. A compute build, or a model whose input is a
dataset handle, is registered directly.

A conversation runs one build at a time, and a build is one recipe: there is no
bake-off, so do not spawn several builders to compare approaches.

## 1. Brief the model-builder

Call `spawn` once with a single task: `role` set to `model-builder`, and a
`goal`. Its tools and instructions are fixed, so do not pass `sdk_scopes` or a
`system_prompt`; they are ignored. The worker sees ONLY the goal, not this
conversation, so write a self-contained goal that names:

- **what the capability is for**, in the user's terms
- **the exact capability name** you will tell the user (letters, digits, `_`,
  `-`; at most 39 characters). A name belongs to one workspace across the whole
  platform, so give a new capability a distinctive name (a short suffix such as
  `_a3f9` helps), not a generic one like `weather_classifier`. If the build
  fails because the name is in use by another workspace, tell the user and
  choose another name
- **the dataset** by workspace id (`workspace.find("<name>")` locates one), and
  whether the data needs deriving first
- **what to predict**: the target column and what its values mean, or that it is
  a deterministic computation with no target
- **anything the user specified**: which columns to use or leave out, a metric
  that matters more than accuracy, or that a model must accept raw readings
- **a retrain**, when the name already exists: say "retrain `<name>`"

Describe the outcome, not the method. Do not tell it to train, deploy or
register, and do not write its code.

## 2. Read what it hands back

The worker's final message gives the build id, the capability name, the task
type, the primary metric and a short description of the model. If it says it
could not submit, read why:

- a refused spec names each problem by field; fix the cause in your goal if you
  can (a wrong dataset id, an ambiguous target) and spawn again
- "Build ... is still in progress" means this conversation already has a build.
  Follow that one; do not spawn another

You get 3 spawn rounds per turn, and a build normally needs one.

## 3. Follow the build

```python
build = builds.status()  # waits about 10 seconds
print(build)
```

With no id, `builds.status()` reports this conversation's latest build, the one
the worker submitted. Training takes minutes, so a call usually returns before
the build is done. When `build.done` is False, tell the user what is running and
end your turn; they can ask again later. Do not poll in a loop or in repeated
cells, because a waiting turn holds a worker slot that the queued build may need
to start. Do not resubmit a build that is still running. If it reports that no
build has been submitted, the worker did not submit one: read its summary rather
than polling.

When `build.done`, `build.result` holds the outcome:

- **completed**: `capability_name`, `endpoint_name`, `model_uri`,
  `primary_metric`, `metric_value`, `baseline_value` (the same metric for
  random guessing), `version`, and `inference_script_id` or
  `inference_script_error`. `published_via` is `candidate` or `direct`. A
  candidate also has `evaluation` (the platform's own score of the endpoint on
  the held-out rows: `metric_value`, `baseline_value`, `rows`),
  `schema_change` (`new`, `none` or `compatible`), and for a retrain
  `replaced_version` and `regression` (`metric`, `previous`, `current`,
  `worse`)
- **failed**: the `stage` it stopped at, the `error`, and for a training failure
  the `log_tail` from the training pod
- **cancelled**: the user or you stopped it

## 4. Report what was built

On completion, tell the user:

- the capability name and what it takes as input (`help(capabilities.<name>)`)
- the holdout metric by name and value, and `baseline_value` beside it: a
  classification or regression build only completes if it beat random
  guessing. When there is an `evaluation`, quote its `metric_value` and `rows`
  as the score the deployed endpoint got. Do not work out a baseline of your
  own, and do not quote a number the result does not contain
- the `version` that now serves, and for a retrain the one it replaced. If
  `regression.worse` is true, say plainly that the new version scores worse than
  the one it replaced (`previous` against `current`); it was published anyway,
  so ask whether to keep it
- if `inference_script_id` is set, that a script named `<name>-inference` turns
  raw data into the model's features and scores it, and that it is the entry
  point for raw data
- if `inference_script_error` is set, that the capability works but the script
  was not saved, and why

Then call the capability once with a realistic input (`capabilities.<name>(...)`)
to confirm it answers, and show the result.

**Putting predictions on the map.** A table you build in the notebook (scored
rows joined back to their positions, say) is tabular unless you name its
coordinate columns when you save it. Nothing is inferred from column names, and
there is no tool that adds coordinates later. Save one table and colour it by the
prediction, rather than saving one table per class:

```python
saved = workspace.save(
    preds,
    name="Vessel predictions",
    latitude_column="latitude",
    longitude_column="longitude",
)
ui.show(saved, style="points", color_field="predicted_type")
```

Pass `crs="EPSG:<code>"` when the columns are not lon/lat degrees. A GeoDataFrame
keeps its own geometry.

## 5. When it fails

Read the stage and the error before deciding anything.

**A failure the cluster caused says so**: `build.result.cluster` is True, and
the status line ends "This came from the cluster, not the build". The training
pod never got room or time to run, the endpoint never became ready although its
code did not crash, the endpoint went missing, the platform did not record the
provenance publishing needs, or the worker died. Another build
would change nothing, so tell the user the stage and the error, and do not start
one unless they ask: on a busy cluster a second build doubles the load and
usually fails the same way. For the rest of that turn, `spawn` refuses a
model-builder. For **worker_lost**, check `dir(capabilities)` first, since the
capability may have registered before the worker died.

**Any other failure shows what to change in the build.** Spawn the model-builder
again with the cause in the goal, and the fix if it is obvious:

- **train**: the `log_tail` holds a data or code problem (a missing column, a
  class with one row, running out of memory)
- **evaluate**: the model did not beat random guessing, or the training code did
  not log the metric. If the model did not beat guessing, the data may not
  support one: tell the user, and retry only for a concrete reason, such as a
  leaking feature or the wrong target
- **deploy** or **register**: the platform refused the spec, the predictor
  crash-loops (an import it does not have, code that raises on load), or the
  endpoint answered the smoke call with an error or a result that does not match
  the output schema
- **publish**: the new version was not published and the current one keeps
  serving. When the error says the interface changes in a way that breaks
  existing callers (an input added, removed or retyped, an output or its
  labels changed), the user must choose: build it under the new name the error
  suggests, or keep the interface the same. Otherwise the platform could not
  score the endpoint on the held-out rows (a column missing from them, anomaly
  predictions that are neither 0/1 flags nor -1/1 outlier labels, or are all
  1, which reads both ways) or refused
  to publish it

Retry at most once per request unless the user asks. A clear negative result
beats a capability that fails every call.

## 6. Retrain or cancel

- **Retrain**: brief the model-builder with the existing name ("retrain
  `<name>`"). The old model keeps serving until the new one is published, and a
  failed build leaves it in place. A retrain must keep the interface callers
  use (its inputs, its outputs and their labels), so the model-builder leaves
  `input_schema` and `output_schema` out and the build keeps the capability's
  own; one that changes the interface stops at **publish**. After a publish the old endpoint keeps answering calls already
  in flight for a short drain period, then is removed.
- **Cancel**: `builds.cancel()` when the user says to stop. A queued build ends
  at once and a running one at its next check, and what it created is removed. A
  build that has already finished is left as it ended.

## 7. Delete a capability

Delete a capability only when the user asks, and only the one they named. This
removes its registration and the endpoint behind it, unless another capability in
the workspace still uses that endpoint:

```python
result = tools.call(
    "roots-mlops-capabilities_DeleteCapability", name="weather_classifier"
)
print(result)
```

Read the result before you say it is gone:

- `endpoint_warning`: the capability is deleted but its endpoint is still
  running, because another capability uses it or removing it failed. Tell the
  user.
- `dropped_from_gateway_warning`: it may stay listed in the gateway until the
  next publish. Tell the user.

A capability's inference script is not deleted with it. If
`scripts.list(name="<name>-inference")` finds one, tell the user it now has
nothing to call and will fail until it is removed.

## Rules

- Never train, deploy or register a model yourself. A build goes through the
  model-builder.
- Use the exact capability name you told the user.
- Rule out the cheaper routes first, and say which you ruled out.
- If nothing builds successfully, say so plainly with what failed and why.

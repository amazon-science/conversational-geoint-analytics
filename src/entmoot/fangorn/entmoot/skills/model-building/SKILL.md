---
name: model-building
description: >-
  Design ONE capability build and hand it to the platform with automl.submit:
  profile the dataset, choose the task type and metric, write the training code
  and the serving contract, then submit. The platform trains, deploys, evaluates
  and publishes the capability from your spec; you never call ml.* yourself.
  Activate before writing any code for a build, ONCE per conversation; these
  instructions stay in context for the rest of the session.
license: Apache-2.0
metadata:
  sdk-scopes: automl
  lead-only: "false"
---

# Building a capability from a spec

You write a **build spec**; the platform runs it. `automl.submit(...)` checks the
spec, queues it, and returns at once with a build id. A worker then trains your
code as a Kubernetes Job, reads your holdout metric back from MLflow, deploys the
model behind a KServe endpoint, and registers it as a capability named
`capability_name`. When your code wrote a holdout, the model is registered as a
candidate, the platform scores the endpoint on the holdout rows, and only then
publishes it. Nothing about the build is decided after you submit, so the spec
has to be right: every mistake below costs a full training run.

You have no `ml` namespace. Do not try to train, deploy, register or poll a job
yourself, and do not wait for the build. Return as soon as it is queued; the
lead follows it.

## The libraries each environment has

Your code runs in three places with three dependency sets. Reaching for a library
the wrong one lacks is the most common self-inflicted failure.

| Where | Has | Does NOT have |
|-------|-----|---------------|
| **Your notebook** (`execute_python`) | `np`, `pd`, `sklearn`, `shapely`, `gpd` (geopandas) pre-bound; stdlib `json`, `math`, `datetime`, `re`, `time`, `statistics`, `collections`, `traceback` | `fangorn.roots.geospatial.science`, `os`, `scipy`, `xgboost`, `mlflow`, `PIL` — the import guard refuses them |
| **The training Job** (`recipe["training_code"]`) | `numpy`, `pandas`, `scipy`, `sklearn`, `xgboost`, `mlflow`, `PIL`, `shapely`, `geopandas`, `fangorn.roots.geospatial.science`, `os` | torch, tensorflow, keras, lightgbm, cv2, statsmodels |
| **The predictor** (`recipe["predictor_code"]`) | `numpy`, `scipy`, `pandas`, `sklearn`, `shapely`, `geopandas`, `fangorn.roots.geospatial.science`, `h3`, `pyarrow` | `mlflow`, `xgboost` |

`import os` belongs only in the training code, which reads its input from
`os.environ`. Your notebook has the SDK objects already in scope. For a neural
net use `sklearn.neural_network.MLPClassifier` or `MLPRegressor`; for gradient
boosting use xgboost (training code only) or `sklearn.ensemble.GradientBoosting*`.

Prefer a `fangorn.roots.geospatial.science` function to hand-rolled code in `training_code` and
`predictor_code`; both runtimes have it, your notebook does not. Import from the
subject that owns the function. The full list is under "Reference: the
`fangorn.roots.geospatial.science` catalogue" at the end of this skill. The ones you will use most:

```python
from fangorn.roots.geospatial.science.features import (
    kinematic_features,
    h3_features,
    temporal_features,
    dwell_features,
    rolling_stats,
    interaction_features,
)
from fangorn.roots.geospatial.science import (
    score_pattern,
    score_presence,
    profile_entity,
    isolation_forest_features,
    zscore_by_cell,
    compare_distributions,
)
```

## 1. Choose the task type and the metric

| task_type | Trains? | primary_metric |
|-----------|---------|----------------|
| `classification` | yes | `f1_macro` or `balanced_accuracy` when classes are imbalanced, else `accuracy` |
| `regression` | yes | `r2` |
| `anomaly_detection` | yes, no `target` | `anomaly_rate` (the fraction of rows flagged) |
| `compute` | no | none: `recipe["predictor_code"]` IS the capability |

Choose `compute` whenever a closed-form rule reproduces the answer: a threshold,
z-score, covariance or Mahalanobis scorer, FFT, or a geometric or temporal
transform. It needs no training Job and no labels.

## 2. Profile the data before writing code

Read the dataset named in your goal: `workspace.schema(dataset_id)` for columns
and types, then `analytics.sql` over ALL rows, never `head()`, which only
samples. Establish:

- the target's values and their balance; imbalance decides the metric above
- nulls, constant columns, and identifier columns that must not be features
- leakage: a column derived from the target, or one only known afterwards
- whether rows are **time-ordered** or **grouped by an entity** (a vessel, a
  station, a sequence). A random split on such data leaks the future or the
  entity into training and reports a fantasy; split by time or by group.

A quick fit in your notebook on a sample is fine for checking that the features
carry signal. The build trains the real model.

If the model needs features that are not raw columns, decide where each lives:

- **Fitted transforms** (scalers, encoders, imputers, PCA): inside an sklearn
  `Pipeline` in the training code, fit after the split.
- **Row-local derivations** (ratios, differences, logs): in the training code,
  and again in `recipe["predictor_code"]` around the bound `model`, so a caller
  can pass raw columns.
- **Derivations across rows** (rolling windows, lags, per-entity aggregates,
  joins to another dataset): compute them in your notebook, save the feature
  table with `saved = workspace.save(features_df, name="...")`, and submit with
  `dataset=saved`. Then add an inference script (section 6) that derives the
  same features from raw data, because a caller cannot supply them.

Never compute a dataset-wide statistic (a mean, a scaler, a target encoding)
into the saved table: the table is split later, so that value has seen the test
rows.

## 3. Write the training code

`recipe["training_code"]` runs in its own pod, which has `numpy`, `pandas`,
`scipy`, `sklearn`, `xgboost`, `mlflow`, `shapely`, `geopandas`,
`fangorn.roots.geospatial.science` and `os`, but not torch, tensorflow, lightgbm or statsmodels.
It must:

- read the data from `os.environ["FANGORN_INPUT_TRAIN_LOCATION"]` with
  `pd.read_parquet`
- split reproducibly with `random_state=42` BEFORE fitting anything, stratifying
  a classification target only when every class has at least 2 rows; use a time
  or group split where section 2 said so
- fit a **random-guess baseline** on the same split:
  `DummyClassifier(strategy="uniform", random_state=42)` for classification,
  `DummyRegressor(strategy="mean")` for regression. Anomaly detection has no
  labels and no baseline.
- log the model's holdout score as `primary_metric` and the baseline's as
  `baseline_<primary_metric>`, both with `mlflow.log_metric` and the same metric
  function. The build reports the first, and fails if it does not beat the
  second, so a model that learned nothing is never deployed.
- write the **holdout**, the test rows the score came from, to
  `os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"]` with `df.to_parquet(...,
  index=False)`: the columns callers send (the `input_schema` properties,
  before any derivation in `predictor_code`) plus the `target` column under
  its own name. Anomaly detection writes the same rows without a target. The
  platform scores the deployed endpoint on these rows with `primary_metric`
  before publishing it, so they must carry every column the endpoint needs.
  An anomaly model's predictions must be 0/1 or true/false flags (1 is an
  anomaly). Convert scikit-learn's -1/1 outlier labels in `predictor_code`
  (`IsolationForest`'s `predict(X) == -1`): raw -1/1 labels that flag no row
  are all 1, which cannot be told from every row flagged, so the platform
  refuses to score them. Skip the holdout when `input_schema` takes a dataset handle; such
  a capability is registered without that evaluation.
- register the model with `mlflow.sklearn.log_model(..., name="model",
  registered_model_name=os.environ["FANGORN_MODEL_NAME"],
  serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE,
  signature=infer_signature(X_test, model.predict(X_test)))`. Without
  cloudpickle the serving runtime cannot load the model; without a signature
  every call fails. Do not pass `input_example`.
- call `mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])` first and
  `print(f"run_id={run.info.run_id}")` inside the run

```python
import os

import mlflow
import mlflow.sklearn
import pandas as pd
from mlflow.models import infer_signature
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import f1_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = ["temperature", "humidity", "wind_speed", "pressure"]
TARGET = "weather"
METRIC = "f1_macro"

df = pd.read_parquet(os.environ["FANGORN_INPUT_TRAIN_LOCATION"])
X, y = df[FEATURES], df[TARGET]
stratify = y if y.value_counts().min() >= 2 else None
X_train, X_test, y_train, y_test = train_test_split(
    X, y, test_size=0.2, random_state=42, stratify=stratify
)

model = Pipeline([
    ("scale", StandardScaler()),
    ("clf", RandomForestClassifier(random_state=42)),
])
model.fit(X_train, y_train)
baseline = DummyClassifier(strategy="uniform", random_state=42).fit(X_train, y_train)

score = f1_score(y_test, model.predict(X_test), average="macro")
baseline_score = f1_score(y_test, baseline.predict(X_test), average="macro")
df.loc[X_test.index, FEATURES + [TARGET]].to_parquet(
    os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"], index=False
)

mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])
with mlflow.start_run() as run:
    mlflow.log_params({"model": "random_forest", "features": ",".join(FEATURES)})
    mlflow.log_metric(METRIC, float(score))
    mlflow.log_metric(f"baseline_{METRIC}", float(baseline_score))
    mlflow.sklearn.log_model(
        model,
        name="model",
        registered_model_name=os.environ["FANGORN_MODEL_NAME"],
        serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE,
        signature=infer_signature(X_test, model.predict(X_test)),
    )
    print(f"run_id={run.info.run_id}")
```

Use sklearn estimators for classification: they take string labels and predict
them back. Keep `framework="xgboost"` for regression, since its serving runtime
returns class-probability vectors rather than labels.

## 4. Write the serving contract

- `input_schema`: a JSON Schema whose `properties` are exactly the features
  `predict` receives, with the training names, in training order. Property names
  must match `^[a-zA-Z0-9_.-]{1,64}$`. An empty `properties` ships a capability
  that fails every call.
- `output_schema`: what callers get back, which is always `{"predictions":
  [...]}` with one entry per record. Submit refuses a schema without a
  top-level `predictions`. A classifier declares its predictions as an enum of
  the ORIGINAL labels:
  `{"type": "object", "required": ["predictions"], "properties": {"predictions":
  {"type": "array", "items": {"enum": ["clear", "rain", "storm"]}}}}`
- `sample_input`: one real row of feature values from the dataset. Registration
  sends it to the endpoint and refuses a response that breaks `output_schema`.
  When `input_schema` takes a dataset handle, pass a handle to the training
  dataset instead; registration refuses a dataset-input build without one.
- `framework`: `"sklearn"` (the default) or `"xgboost"`.

## 5. Compute builds

`recipe["predictor_code"]` defines `predict(payload) -> dict`. It is called with
ONE record (a dict of the `input_schema` fields) and returns ONE dict; the
platform handles batching. Callers receive those dicts as
`{"predictions": [<dict>, ...]}`, so `output_schema` describes that envelope,
with your dict under `items`. For `predict` returning `{"status": "alert"}`:
`{"type": "object", "required": ["predictions"], "properties": {"predictions":
{"type": "array", "items": {"type": "object", "required": ["status"],
"properties": {"status": {"enum": ["alert", "ok"]}}}}}}`

The serving runtime has `numpy`, `scipy`, `pandas`,
`sklearn`, `shapely`, `geopandas` and `fangorn.roots.geospatial.science`, but no `mlflow` and no
`xgboost`. Compute every constant (means, a covariance and its inverse,
thresholds) in your notebook with numpy and write the numbers into the code.
A compute build has no `training_code`, `dataset`, `target` or `primary_metric`.

For a trained model, `predictor_code` is optional and wraps the model: the
platform binds the loaded model to the global `model` before serving. Never load
it yourself.

## 6. Add an inference script when callers start from raw data

When section 2 put features in a saved table, add `recipe["inference_script"]`:

- `code`: Python that fetches raw data, derives the same features the table
  holds, and calls `capabilities.<capability_name>(...)` per row. Reference what
  varies per run as `$params.<name>`.
- `params`: default values for those parameters.
- `description`: what the script scores.

The platform checks it when you submit (it must parse, and every `$params.<name>`
needs a default in `params`), then saves it as `<capability_name>-inference`
once the capability has registered. A build that fails earlier saves nothing,
and if the save itself fails the build still completes and its result says so.
A saved script runs with
`workspace`, `data`, `capabilities`, `analytics`, `geo`, `spatial`, `artifacts`,
`alerts` and `tools`, and nothing else: no `automl`, no `notes`. Copy the
feature code you ran in your notebook rather than rewriting it, so training and
scoring derive the features identically.

## 7. Describe it for callers

`description` says what the capability predicts, how well, and its limits.
`instructions` uses these four headings: `## Data sources`, `## Preprocessing`,
`## Invocation`, `## Caveats`. Name the inference script under
`## Invocation` when there is one.

## 8. Submit, and return

```python
build = automl.submit(
    objective="Classify the weather from station readings.",
    capability_name="weather_classifier",
    task_type="classification",
    dataset=ds,  # the handle or its id
    target="weather",
    primary_metric="f1_macro",
    recipe={
        "training_code": TRAINING_CODE,
        "input_schema": input_schema,
        "output_schema": output_schema,
        "sample_input": sample_input,
        "description": "...",
        "instructions": "## Data sources\n...",
    },
)
print(build)
```

- A refused spec names each problem by field (`recipe.input_schema: ...`). Fix
  exactly those and submit again.
- "Build ... is still in progress" means this conversation already has a build.
  Do not cancel it; report it.
- Reusing an existing `capability_name` retrains that capability: it keeps its
  name, and the old model serves until the new one is published. A retrain must
  keep the interface callers use, so leave `input_schema` and `output_schema`
  out of its recipe: the build takes the capability's own, exactly as callers
  know it. Train on the same features under the same names, keep a classifier's
  labels, and keep the kind (do not add or drop `predictor_code`). A retrain
  that changes its interface fails before it is published; build it under a new
  name instead.

Finish with the build id, the capability name, the task type, the primary
metric, and two sentences on the model and its features. If you could not
submit, say what stopped you.

## Rules

- Real workspace data only. Never invent rows, columns, labels or results.
- One build. Submit again only after a refusal.
- Use the exact `capability_name` your goal gives you.

## Reference: the `fangorn.roots.geospatial.science` catalogue

Every public name, by the subject module that owns it (`from fangorn.roots.geospatial.science.<subject> import <name>`). Your notebook cannot import it; write against it in `training_code` and `predictor_code`.

- **cells**: `compute_cell_axial_reversal`, `compute_cell_counts`, `compute_cell_kinematics`, `detect_cell_cycles`
- **density**: `KdeGridBounds`, `build_grid`, `evaluate_density_grid`, `find_hotspots`, `grid_resolvable_bandwidth_km`, `hit_rate`, `kde_grid_bounds`, `log_density_lift`, `pai`, `pei`, `profile_region`, `temporal_discrimination_auc`
- **features**: `dwell_features`, `h3_features`, `interaction_features`, `kinematic_features`, `rolling_stats`, `temporal_features`
- **kde**: `CompositeCyclicDecayKernel`, `CyclicGaussianKernel`, `CyclicKernel`, `DecayKernel`, `GaussianKernel`, `Kernel`, `ProductKDE`, `SpatialKernel`, `VonMisesKernel`
- **movement**: `cell_dwell`, `compute_kinematics`, `dwell_analysis`, `dwell_profile`, `extract_corridors`, `segment_tracks`, `tag_visits`, `track_summary`, `visit_sequences`
- **network**: `flow_asymmetry`, `network_stats`, `od_matrix`
- **prediction**: `Branch`, `DrawDiscipline`, `EvaluationWindow`, `KernelConfig`, `RouteDeviationRecord`, `SubsetAxis`, `SubsetManifest`, `TrackPool`, `TrainingSubset`, `TransitionTable`, `TransitionTableCache`, `ade`, `ade_by_step`, `best_of_n_ade`, `best_of_n_fde`, `build_subset_manifest`, `count_evaluation_windows`, `crps_energy`, `densify_positions`, `detect_sampling_interval`, `draw_track_keys`, `draw_transition_indices`, `evaluate_route_deviations`, `extract_transitions`, `fde`, `fde_by_step`, `iter_evaluation_windows`, `materialize_subset`, `predict_beam`, `predict_beam_batch`, `predict_diverse`, `prepare_track_times`, `select_eval_indices`, `split_by_time`, `subset_overlap`, `temporal_prefix_keys`, `temporal_prefix_window`, `to_naive_utc`, `top1_ade`, `top1_fde`, `write_subsets`
- **schema**: `TrackSchema`, `parse_timestamps`, `resolve_col`, `resolve_cols`
- **scoring**: `isolation_forest_features`, `profile_entity`, `score_destination`, `score_entity_population`, `score_pattern`, `score_presence`, `score_route_deviation`, `score_transit_time`, `zscore_by_cell`
- **signal**: `analyze_cell_periodicity`, `analyze_circular`, `analyze_cross_correlation`, `analyze_distribution`, `analyze_periodicity`, `analyze_spatial`, `analyze_spatial_autocorrelation`, `analyze_spatiotemporal_interaction`, `analyze_temporal_autocorrelation`, `analyze_trend`, `classify_period_relationships`, `estimate_bandwidth`, `regular_grid_coverage`
- **spatial**: `CorrelationBackend`, `DataFrameBackend`, `assign_h3_cells`, `bearing`, `correlation_matrix`, `h3_resolution_for_distance`, `haversine`, `interpolate_great_circle`, `min_haversine_to_route`, `pairwise_cooccurrence`, `spacetime_correlate`
- **stats**: `compare_distributions`

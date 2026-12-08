"""SDK ``automl`` namespace — hand a capability build to the worker.

The agent writes the build spec; the worker trains, deploys and registers it
without an LLM, and the agent follows it by build id:

    build = automl.submit(objective=..., capability_name="quake_risk", ...)
    build = automl.status(build.build_id)   # waits a few seconds, then reports

Maps to (the agent never types these — it uses automl.*):
    automl.submit(...) → entmoot-local_SubmitBuild
    automl.status/cancel → as ``builds.*``, which this namespace extends

All three are served in-process by ``LocalToolHandler``. Tool names come from
``domain/local_tool_suites`` via ``tool_for(...)``, so this module cannot drift
from the handler that serves them.
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.domain.local_tool_suites import tool_for
from fangorn.entmoot.infrastructure.sandbox.sdk._refs import resolve_id
from fangorn.entmoot.infrastructure.sandbox.sdk.builds import BuildsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import catalog_full
from fangorn.entmoot.infrastructure.sandbox.sdk.results import BuildStatusResult

_SUBMIT_TOOL = tool_for("automl.submit")


class AutomlNamespace(BuildsNamespace):
    """SDK automl.* namespace — submit, follow and cancel capability builds."""

    @catalog_full
    def submit(
        self,
        *,
        objective: str,
        capability_name: str,
        task_type: str,
        recipe: dict[str, Any],
        dataset: Any = None,
        target: str | None = None,
        primary_metric: str | None = None,
    ) -> BuildStatusResult:
        """Queue a capability build for the worker to train, deploy and register.

        Returns at once with the queued build; follow it with automl.status().
        The spec is checked on submit: a missing field, an unknown dataset or
        column, or a metric that does not suit the task comes back as an error
        to fix and resubmit. A conversation runs one build at a time.

        Reusing an existing capability_name retrains that capability in place:
        it keeps its name and id and switches to the new model once that passes
        registration's check, and a failed build leaves the current one serving.

        primary_metric allowed for each task_type:
        - classification: accuracy, balanced_accuracy or f1_macro
        - regression: r2
        - anomaly_detection: anomaly_rate (no target)
        - compute: none; deploys recipe["predictor_code"] and trains nothing

        recipe keys:
        - training_code: training script under ml.train's contract. It must
          also call mlflow.log_metric(primary_metric, value) on the held-out
          split; that logged value is what the build reports. For
          classification and regression it must log the same metric for a
          random-guess baseline as baseline_<primary_metric> (a uniform
          DummyClassifier, or a mean DummyRegressor); the build fails unless
          the model beats it. Unless input_schema takes a dataset handle, it
          must also write the held-out rows, as callers will send them plus
          the target column (anomaly detection: without one), to
          os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"] with df.to_parquet.
        - predictor_code: source defining predict(payload), in ml.deploy's code
          modes. The whole capability for a compute build, otherwise optional
          feature derivation around the model.
        - framework: "sklearn" (default) or "xgboost".
        - input_schema: JSON Schema of one call's input.
        - output_schema: JSON Schema of the response callers receive, which is
          {"predictions": [...]} with one entry per record. It must declare
          that top-level "predictions" array.
          A retrain leaves input_schema and output_schema out: the build keeps
          the capability's own, so callers' interface cannot drift. A new
          capability needs both.
        - sample_input: a payload the capability must answer at registration.
        - description: what the capability does.
        - instructions: how to call it, and its caveats.
        - inference_script: optional {code, params, description} for a script
          that derives the model's features from raw data and scores them. It
          is checked on submit like scripts.check, and saved as
          "<capability_name>-inference" once the capability registers; if the
          save fails the build still completes and its result says so.

        Args:
            objective: What the capability is for, in the user's terms.
            capability_name: Name it registers under (letters, digits, _ and -;
                at most 39 characters).
            task_type: classification, regression, anomaly_detection or compute.
            recipe: The code and serving contract described above.
            dataset: Training dataset handle or id. Not used by a compute build.
            target: Label column. Not used by anomaly_detection or compute.
            primary_metric: Holdout metric from the table above.
        """
        spec: dict[str, Any] = {
            "objective": objective,
            "capability_name": capability_name,
            "task_type": task_type,
            "target": target,
            "primary_metric": primary_metric,
            "recipe": recipe,
        }
        if dataset is not None:
            spec["dataset_id"] = resolve_id(
                dataset,
                prefix="`dataset` must be a dataset handle or its id.",
                suffix="Pass the handle you got back from data.sources.* or "
                "analytics.sql.",
            )
        result = self._invoker.invoke(_SUBMIT_TOOL, {"spec": spec})
        return BuildStatusResult.model_validate(result)


__all__ = ["AutomlNamespace"]

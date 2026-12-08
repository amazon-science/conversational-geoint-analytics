"""SDK ml namespace — ML training, deployment, and MLflow inspection.

Three composable primitives:
  ml.train(code, dataset_id, ...) → runs training in K8s Job, returns model_uri
  ml.deploy(code=...) or ml.deploy(model_uri=...) → deploys to KServe endpoint
  ml.register_endpoint(deployment, ...) → makes endpoint invokable as capability

The agent composes them:
  Trained ML: train() → deploy(model_uri) → register_endpoint()
  Stateless compute: deploy(code) → register_endpoint()

Maps to:
    ml.train(code, dataset_id, ...)            → roots-mlops-training_Train
    ml.deploy(code=..., model_uri=..., ...)    → roots-mlops-training_Deploy
    ml.job_status(job_id)                      → roots-mlops-training_GetTrainingJobStatus
    ml.register_endpoint(deployment, ...)      → roots-mlops-capabilities_RegisterCapability
    ml.register_candidate(deployment, ...)     → roots-mlops-capabilities_RegisterCapability
    ml.list_versions(name)                     → roots-mlops-capabilities_ListCapabilityVersions
    ml.evaluate_version(name, version, ...)    → roots-mlops-capabilities_EvaluateCapabilityVersion
    ml.publish_version(name, version)          → roots-mlops-capabilities_PublishCapabilityVersion
    ml.delete_capability(name)                 → roots-mlops-capabilities_DeleteCapability
    ml.invoke_capability(name, payload)        → roots-mlops-capabilities_{name}
    ml.endpoints()                             → roots-mlops-kserve_ListEndpoints
    ml.endpoint_status(name)                   → roots-mlops-kserve_GetEndpoint
    ml.experiments()                           → roots-mlops-training_ListExperiments
    ml.experiment(name)                        → roots-mlops-training_GetExperiment
    ml.runs(experiment)                        → roots-mlops-training_ListRuns
    ml.run(run_id)                             → roots-mlops-training_GetRun
    ml.models()                                → roots-mlops-training_ListRegisteredModels
    ml.model(model_name)                       → roots-mlops-training_GetRegisteredModel
    ml.metrics(model_name=..., job_id=...)      → roots-mlops-training_GetTrainingMetrics
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolError,
    SDKToolInvoker,
    catalog_full,
)
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.heartwood.models import WorkspaceRef

_TRAIN_TIMEOUT_S = 30.0

# Inline-wait training defaults. ml.train(wait=True) polls the K8s Job to
# completion in this sandbox worker thread — time.sleep() blocks only that
# thread, so sibling workers and the event loop keep running. The agent stays
# alive to iterate (compare models, retry, deploy) like a notebook scientist.
#
# Polling ramps: short intervals up front so a fast sklearn job (which can
# finish in ~15s) is caught almost immediately, then backs off to the steady
# interval so a multi-minute job isn't hammered. Without the ramp a fixed 15s
# interval that sleeps *before* the first check wastes ~a full interval on
# every quick job. The steady interval is the floor used once the ramp is
# exhausted (and is what callers/tests override via ``poll_interval_s``).
#
# The ramp extends through ~15s (checks land at t≈2,6,14,24,…) so a job that
# finishes around 15s — the common fast-sklearn case — is observed within a few
# seconds rather than ~14s late.
# GetTrainingJobStatus is a cheap K8s GET and is thrash-guard-exempt
# (_POLL_EXEMPT_TOOLS), so the extra polls on a long job are harmless.
_POLL_INTERVAL_S = 10.0
_POLL_BACKOFF_SCHEDULE_S = (2.0, 4.0, 8.0, 10.0)
_POLL_TIMEOUT_S = 1800.0
_TERMINAL_JOB_STATES = {"Succeeded", "Failed"}

# Ceiling on ml.deploy()'s inline wait for the endpoint to become READY (image
# pull + model-server startup). Covers a cold-node image pull.
_ENDPOINT_READY_TIMEOUT_S = 300.0
# A GetEndpoint miss for a beat after create is normal; a roots-mlops-kserve that is
# absent, denied, or erroring is not. Stop after this many CONSECUTIVE lookup
# failures rather than burning the whole budget and then reporting no cause.
_MAX_ENDPOINT_LOOKUP_FAILURES = 3

_DEFAULT_MAX_WAIT_S = 300.0

# Circuit breaker: after this many consecutive failed trainings, ml.train()
# stops submitting new K8s Jobs and raises a terminal error. A repeatedly
# failing training run is almost always an infra/data problem (bad region,
# missing input, OOM) the agent can't fix by rewriting its script — so we
# fail loudly and bound the wasted Jobs instead of letting it resubmit
# indefinitely.
_MAX_CONSECUTIVE_TRAIN_FAILURES = 3


class _TrainingStillRunning(Exception):
    """Internal signal: a patience budget elapsed with the job still running.

    Not an error — the caller catches it and hands back a running handle the
    agent can poll later. Kept private to the module; never surfaces to the
    agent.
    """

    def __init__(self, job_id: str, pending_reason: str | None = None) -> None:
        self.job_id = job_id
        self.pending_reason = pending_reason
        super().__init__(f"Training job {job_id!r} still running at patience budget")


def _removed_job_error(last: dict[str, Any]) -> str:
    """Why a training Job that was deleted while it was polled produced nothing."""
    reason = last.get("pending_reason")
    if reason:
        return (
            f"the training job was removed before its pod started ({reason}). "
            "The mlops-reaper removes a training Job whose pod waits too long "
            "for room on the cluster."
        )
    return "the training job was removed before it finished"


def _parse_structured_response(raw: Any) -> dict[str, Any]:
    """Extract JSON from an MCP text response's first line."""
    if isinstance(raw, dict) and "text" in raw:
        first_line = raw["text"].split("\n", 1)[0].strip()
        try:
            return json.loads(first_line)
        except (json.JSONDecodeError, TypeError):
            return raw
    return raw


class TrainingJobFailed(RuntimeError):
    """A training Job ended Failed. Carries the Job's error and its log tail."""

    def __init__(self, job_id: str, error: str | None, log_tail: str | None) -> None:
        self.job_id = job_id
        self.error = error
        self.log_tail = log_tail
        detail = error or log_tail or "no detail"
        super().__init__(f"Training job {job_id!r} failed: {detail}")


class TrainingRegisteredNoModel(RuntimeError):
    """A training Job succeeded, but none of its runs registered a model version."""

    def __init__(self, job_id: str, detail: str | None) -> None:
        self.job_id = job_id
        super().__init__(
            f"Training job {job_id!r} registered no model: "
            f"{detail or 'no model version came from its runs'}"
        )


class TrainingStopped(RuntimeError):
    """Polling was stopped by the namespace's ``should_stop`` and the Job cancelled."""


class MLNamespace(SandboxNamespace):
    """SDK ml.* namespace for training and deployment.

    Training is opt-in sync vs async, like a notebook scientist choosing to
    block on a quick job or fire-and-forget a long one:

      * ``ml.train(...)`` / ``ml.train(..., wait=True)`` (default) submits the
        K8s Job and polls it to completion inline, returning the full result
        (model_uri etc.) ready for ``ml.deploy()``.
      * ``ml.train(..., background=True)`` submits and returns immediately with
        ``{job_id, status: "running", ...}``. The agent does other work and
        checks ``ml.job_status(job_id)`` when it wants — for long (e.g. hours)
        jobs where blocking would waste the session.
    """

    def __init__(
        self,
        invoker: SDKToolInvoker,
        poll_interval_s: float = _POLL_INTERVAL_S,
        poll_timeout_s: float = _POLL_TIMEOUT_S,
        poll_backoff_schedule_s: tuple[float, ...] = _POLL_BACKOFF_SCHEDULE_S,
        default_max_wait_s: float | None = None,
        endpoint_ready_timeout_s: float | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self._invoker = invoker
        # Checked on every training poll; when it returns True the Job is
        # cancelled and the poll raises TrainingStopped. Checked too while a
        # deploy waits for its endpoint, which then comes back not ready.
        self._should_stop = should_stop
        self._poll_interval_s = poll_interval_s
        self._poll_timeout_s = poll_timeout_s
        self._poll_backoff_schedule_s = poll_backoff_schedule_s
        self._endpoint_ready_timeout_s = (
            _ENDPOINT_READY_TIMEOUT_S
            if endpoint_ready_timeout_s is None
            else endpoint_ready_timeout_s
        )
        # Ceiling on inline wait when train() is called without an explicit
        self._default_max_wait_s = (
            _DEFAULT_MAX_WAIT_S if default_max_wait_s is None else default_max_wait_s
        )
        # Circuit breaker state. One MLNamespace is built per agent (lead or
        # spawned worker), so this counts consecutive failed trainings within
        # a single agent's session.
        self._consecutive_failures = 0

    def _poll_sleep_s(self, attempt: int) -> float:
        """Seconds to sleep before poll ``attempt`` (0-based).

        Ramps through the backoff schedule, then holds at the steady interval.
        Each ramp step is capped at the steady interval so that an overridden
        (e.g. 0.0 in tests, or a deliberately short) interval stays flat and
        fast — the ramp only ever *shortens* early waits, never lengthens them.
        """
        if attempt < len(self._poll_backoff_schedule_s):
            return min(self._poll_backoff_schedule_s[attempt], self._poll_interval_s)
        return self._poll_interval_s

    @catalog_full
    def train(
        self,
        code: str,
        *,
        capability_name: str,
        dataset_id: "str | WorkspaceRef | dict[str, Any] | None" = None,
        resources: dict[str, Any] | None = None,
        framework: str = "sklearn",
        wait: bool | None = None,
        background: bool = False,
        max_wait_s: float | None = None,
    ) -> dict[str, Any]:
        """Submit model training as a Kubernetes Job and poll it to completion.

        Use this when you need to LEARN from data. Returns the full result
        (model_uri, run_id, ...) ready for ml.deploy() — unless the job is still
        running at the patience budget, in which case it hands back
        {job_id, status: "running"} to check with ml.job_status(job_id).

        The training script MUST:
          - read data from os.environ["FANGORN_INPUT_TRAIN_LOCATION"]
            (pd.read_parquet on that path)
          - do a REPRODUCIBLE split: train_test_split(..., test_size=0.2,
            random_state=42); fit ONLY on train. For classification, stratify
            ONLY when every class has >=2 members — pass stratify=y after
            checking `y.value_counts().min() >= 2`, else stratify=None.
            Stratifying a target with singleton classes raises "The least
            populated class in y has only 1 member" and the Job fails; a
            high-cardinality / free-text target (e.g. many one-off labels) is
            the common trigger — collapse rare classes or drop stratify there.
          - mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])
          - mlflow.log_params(...) + mlflow.log_metrics(...) on the held-out
            split (so the run is auditable + repeatable)
          - register via mlflow.sklearn.log_model(..., registered_model_name=
            os.environ["FANGORN_MODEL_NAME"],
            serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE)
            IMPORTANT: always pass serialization_format=cloudpickle for sklearn
            models. The KServe sklearn server cannot deserialise the default
            skops format — it will return 404 ("model does not exist") at serve
            time. For xgboost, use mlflow.xgboost.log_model (no format needed).
          - ALWAYS pass signature=mlflow.models.infer_signature(X_test,
            model.predict(X_test)). WITHOUT a signature the capability registers
            with an empty input schema and every invocation fails ("no features
            to predict on"). Do NOT pass input_example= — the schema comes from
            the signature, and the example files MLflow writes collide with
            KServe's model-file glob at serve time.
          - print run_id=<mlflow_run_id>
          - write the held-out rows it scored the model on, as callers will
            send them plus the label column, to
            os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"] with df.to_parquet

        Args:
            code: Python training script (see the requirements above).
            capability_name: The MCP-tool-safe identifier for this
                capability (letters/digits/underscore/hyphen).
            dataset_id: Training dataset ID (resolved by the gateway).
            resources: Resource hints (memory_gb, cpu, gpu, runtime_image).
            framework: Model framework.
            wait: Block until the job finishes and return the full result
                (model_uri etc.). Defaults to the namespace default (True).
            background: Submit and return immediately with the job_id; poll
                later via ``ml.job_status(job_id)``. Use for long jobs.
                Mutually exclusive with ``wait=True``.
            max_wait_s: Patience budget. Poll inline up to this many seconds;
                if the job is STILL running when the budget elapses, stop
                polling and hand back ``{job_id, status: "running"}`` (the same
                shape as ``background=True``) instead of blocking longer — check
                it with ``ml.job_status(job_id)``, possibly on a later turn.
                ``None`` keeps the hard poll timeout (raise on elapse). Ignored
                when ``background=True``.

        Returns:
            wait/poll: {capability_name, model_name, model_uri (the exact
                version this job registered), model_version, run_id,
                framework, job_id, dataset (the objects the job read: id,
                location, objects, bytes, manifest_sha256, manifest_uri),
                training_image ({image, image_id}, or None with a
                training_image_error), holdout ({location, bytes}, or None
                with a holdout_error), environment ({release, python_version,
                sklearn_version, packages_sha256}, or None with an
                environment_error), status: "completed"} — ready for
                ml.deploy().
            background / patience exceeded: {capability_name, model_name,
                job_id, framework, status: "running"} — check
                ml.job_status(job_id) later.
        """
        if background and wait:
            raise ValueError("ml.train: pass either wait=True or background=True.")
        should_wait = background is False and (True if wait is None else wait)
        # An explicit max_wait_s wins; otherwise fall back to the operator-set
        # default (if any), so a deployment can cap inline wait globally.
        if max_wait_s is None:
            max_wait_s = self._default_max_wait_s

        if self._consecutive_failures >= _MAX_CONSECUTIVE_TRAIN_FAILURES:
            raise RuntimeError(
                f"ml.train aborted: {self._consecutive_failures} training jobs "
                "failed in a row. This is an infrastructure or data problem "
                "(e.g. unreadable input, wrong region, out-of-memory), not "
                "something more script edits will fix. Stop retrying and report "
                "the last training error to the user so they can decide how to "
                "proceed."
            )

        args: dict[str, Any] = {
            "code": code,
            "capability_name": capability_name,
            "resources": resources or {},
            "framework": framework,
        }
        if dataset_id is not None:
            args["dataset"] = self._invoker.coerce_ref(dataset_id)

        raw = self._invoker.invoke(
            "roots-mlops-training_Train", args, timeout=_TRAIN_TIMEOUT_S
        )
        submission = _parse_structured_response(raw)

        if should_wait:
            # Poll the job (in this sandbox thread) and return the full result
            # the agent needs to deploy. Track the outcome so the circuit
            # breaker can trip on a run of failures. With a patience budget,
            # a job still running at the budget yields a running handle (not
            # an error) — that is not a failure, so the breaker is untouched.
            try:
                result = self._poll_to_completion(
                    submission, framework, max_wait_s=max_wait_s
                )
            except _TrainingStillRunning as e:
                return self._running_handle(
                    submission, capability_name, framework, e.pending_reason
                )
            except Exception:
                self._consecutive_failures += 1
                raise
            self._consecutive_failures = 0
            return result

        # Background: hand the job_id back immediately so the agent can keep
        # working and poll ml.job_status(job_id) on its own cadence.
        return self._running_handle(submission, capability_name, framework)

    def _running_handle(
        self,
        submission: dict[str, Any],
        capability_name: str,
        framework: str,
        pending_reason: str | None = None,
    ) -> dict[str, Any]:
        """The 'still running' result shape — job_id to poll or report up."""
        handle = {
            "capability_name": submission.get("capability_name", capability_name),
            "model_name": submission.get("model_name", ""),
            "job_id": submission.get("job_id", ""),
            "framework": framework,
            "status": "running",
        }
        if pending_reason:
            handle["pending_reason"] = pending_reason
        return handle

    def _poll_to_completion(
        self,
        submission: dict[str, Any],
        framework: str,
        max_wait_s: float | None = None,
    ) -> dict[str, Any]:
        """Poll a submitted training job until terminal, return full result.

        Reuses the existing ``roots-mlops-training_GetTrainingJobStatus`` tool. On
        success, returns the ``models:/<scoped_model>/<version>`` URI of the
        version this Job registered, so the deploy serves exactly that model.
        The worker derives input/output schemas from its in-scope feature
        matrix, so we don't need to introspect the MLflow signature here.

        Args:
            submission: The submission dict from the Train tool (carries
                job_id, model_name, capability_name).
            framework: Model framework, echoed back for deploy().
            max_wait_s: Patience budget. When set and the job is still
                running after this many seconds, raise
                :class:`_TrainingStillRunning` so the caller can hand back a
                running handle instead of blocking. ``None`` uses the hard
                poll timeout (raise RuntimeError on elapse).

        Returns:
            Result dict with capability_name, model_name, model_uri,
            model_version, run_id, framework, job_id, the submission's
            dataset, the status's training_image, holdout and environment
            (and training_image_error, holdout_error or environment_error
            when there is one), status="completed".

        Raises:
            _TrainingStillRunning: If a patience budget elapses with the job
                still running (an expected yield, not a failure).
            TrainingRegisteredNoModel: If the job succeeded without
                registering a model version.
            RuntimeError: If the job fails or the hard poll timeout elapses.
        """
        job_id = submission.get("job_id", "")
        model_name = submission.get("model_name", "")
        capability_name = submission.get("capability_name", "")
        if not job_id:
            raise RuntimeError(
                "Training submission did not return a job_id; cannot poll."
            )

        # Check first, then sleep — so a job that's already terminal is caught
        # without a wasted leading sleep, and the ramped backoff only spaces
        # out subsequent polls. A patience budget (max_wait_s) bounds total
        # wait separately from the hard timeout: hitting it yields a running
        # handle, hitting the hard timeout is an error.
        now = time.monotonic()
        poll_start = now
        hard_deadline = now + self._poll_timeout_s
        patience_deadline = now + max_wait_s if max_wait_s is not None else None
        status = "Pending"
        last: dict[str, Any] = {}
        attempt = 0
        while True:
            try:
                current = self.job_status(job_id)
            except SDKToolError as e:
                # Deleted by someone else while it was polled, so its code never
                # finished. The status seen before says whether it ever started.
                if e.error_code != ErrorCode.TRAINING_JOB_NOT_FOUND.value:
                    raise
                raise TrainingJobFailed(job_id, _removed_job_error(last), None) from e
            last = current
            status = last.get("status", "Pending")
            if status in _TERMINAL_JOB_STATES:
                break
            if self._should_stop is not None and self._should_stop():
                self.cancel_job(job_id)
                raise TrainingStopped(f"Training job {job_id!r} was stopped.")
            now = time.monotonic()
            if patience_deadline is not None and now >= patience_deadline:
                logger.info(
                    "ml.train patience budget elapsed; handing back running job",
                    job_id=job_id,
                    max_wait_s=max_wait_s,
                    last_status=status,
                )
                raise _TrainingStillRunning(job_id, last.get("pending_reason"))
            if now >= hard_deadline:
                raise RuntimeError(
                    f"Training job {job_id!r} did not finish within "
                    f"{self._poll_timeout_s:.0f}s (last status: {status})."
                )
            self._invoker.publish_status(
                f"Training {framework} model — {int(now - poll_start)}s elapsed "
                f"(job {status.lower()}). This runs as a Kubernetes job; polling…"
            )
            time.sleep(self._poll_sleep_s(attempt))
            attempt += 1

        if status != "Succeeded":
            raise TrainingJobFailed(job_id, last.get("error"), last.get("log_tail"))

        # A "Succeeded" Job only proves the container exited 0, not that the
        # code registered a model.
        if not last.get("model_uri"):
            raise TrainingRegisteredNoModel(job_id, last.get("model_error"))
        result = {
            "capability_name": capability_name,
            "model_name": model_name,
            # models:/<name>/<version>: the version this Job registered.
            "model_uri": last["model_uri"],
            "model_version": last.get("model_version"),
            "run_id": last.get("run_id"),
            "framework": framework,
            "job_id": job_id,
            "dataset": submission.get("dataset"),
            "training_image": last.get("training_image"),
            "holdout": last.get("holdout"),
            "environment": last.get("environment"),
            "status": "completed",
        }
        for error in ("training_image_error", "holdout_error", "environment_error"):
            if last.get(error):
                result[error] = last[error]
        return result

    def deploy(
        self,
        code: str | None = None,
        *,
        model_uri: str | None = None,
        capability_name: str,
        input_schema: dict[str, Any],
        output_schema: dict[str, Any],
        model_name: str | None = None,
        sample_input: dict[str, Any] | None = None,
        kind: str | None = None,
        framework: str = "sklearn",
        resources: dict[str, Any] | None = None,
        code_uri: str | None = None,
        code_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Deploy a predictor as a KServe endpoint.

        Three modes (at least one of ``code`` or ``model_uri`` required):

        1. **Stateless compute** (code=): Deploy self-contained Python source.
           The code must define ``predict(payload) -> dict``. Use for
           deterministic compute that needs no trained model — FFT, KDE,
           distance/z-score scoring, geometric or temporal transforms.
           I/O contract — write to it exactly and you never touch KServe's
           wire format: your ``predict`` is called with ONE input record (a
           plain dict of your ``input_schema`` fields, e.g.
           ``{"mag": 4.9, "mean": 2.9, "std": 1.9}``) and must return ONE dict.
           The runtime unwraps KServe's ``{"instances": [...]}`` envelope,
           calls you once per record, and re-wraps the results — do NOT read
           ``payload["instances"]`` or handle batching yourself.
           The compute runtime bundles numpy, scipy, pandas, scikit-learn and
           fangorn.roots.geospatial.science — and NOTHING ELSE. In particular it has **no
           mlflow** and **no xgboost**: ``import mlflow`` will crash the
           endpoint on startup and is rejected at deploy time.

        2. **Trained model** (model_uri=): Deploy an MLflow artifact on
           KServe's built-in serving runtime for the framework — pass
           ``framework="sklearn"`` (kserve-sklearnserver) or
           ``framework="xgboost"`` (kserve-xgbserver). These images already
           contain the framework and the model loader; you write NO serving
           code. Pass the model_uri from ``ml.train()``. Correct when callers
           can supply the model's inputs directly.

        3. **Model-backed compute** (code= AND model_uri=): Deploy source that
           derives features from raw input and then calls the model. The
           platform loads the artifact and binds it to your module as a global
           named ``model`` before serving — call ``model.predict(...)`` and
           never load it yourself (``import mlflow`` is still rejected). Use
           this when the model was trained on features a caller cannot supply,
           especially aggregations (many raw rows become one feature row). The
           endpoint then accepts a dataset reference, which it resolves with
           ``read_dataset`` — injected as a global exactly like ``model``:

               def predict(payload):
                   raw = read_dataset(payload["dataset"])
                   return {"predictions":
                           model.predict(engineer_features(raw)).tolist()}

           Use ``read_dataset``, not ``pd.read_parquet("s3://...")``: the
           serving image has no s3fs, so a direct S3 path read fails at
           request time even though the deploy succeeded. It returns a
           DataFrame and accepts the handle dict or a bare location. Only
           locations inside the capability's workspace are accepted.

        FITTED preprocessing (scaling, target/one-hot encoding, log-transform
        of the target) is a separate concern from mode 3 and must still be
        baked into the logged artifact at train time — never re-implemented in
        a predictor, which strands you with unfit/guessed parameters:
          - sklearn: wrap steps in ``sklearn.pipeline.Pipeline([... , model])``
            and log THE PIPELINE (it carries fitted scalers/encoders).
          - custom logic (e.g. a log-transformed target you must invert): log a
            ``mlflow.pyfunc.PythonModel`` whose ``predict`` wraps the model.
        The fitted parameters travel with the artifact. Mode 3 handles the
        STATELESS derivations around it.

        Args:
            code: Python source defining the predictor.
            model_uri: MLflow model artifact URI from ml.train().
            capability_name: Identifier for this capability.
            input_schema: JSON Schema describing predict input.
            output_schema: JSON Schema describing predict output as callers
                receive it. register_endpoint rejects an endpoint whose
                smoke response violates it; a classifier declares its
                predictions as an enum of the original labels.
            sample_input: Example payload for register-time smoke test.
            kind: Transport kind. Defaults to 'compute' for code,
                'tabular' for model_uri.
            framework: Model framework (only used with model_uri).
            resources: Resource hints {memory, cpu}.
            code_uri: Instead of ``code``, predictor code an earlier deploy of
                this capability stored (its ``artifacts.code.uri``).
            code_sha256: The digest recorded with ``code_uri``; the deploy is
                refused unless the stored files still hash to it.

        Blocks until the endpoint is actually serving. Creating the
        InferenceService is instant, but the predictor then pulls its image and
        starts the model server (30s–a few minutes). This waits for READY and
        emits progress, so the returned deployment is guaranteed callable — you
        can pass it straight to ``ml.register_endpoint`` or predict against it
        without a readiness dance. Do NOT treat a fresh deploy as "unreachable"
        and redeploy a simpler model; if it isn't up yet this tells you.

        Returns:
            A deployment dict compatible with ``ml.register_endpoint``:
            capability_name, endpoint_name, input_schema, output_schema,
            kind, status. Augmented with ``ready`` (bool) and
            ``endpoint_status``; when not ready, ``status_message`` carries the
            actual cause (image pull, probe failure, a model that won't load) so
            you fix that rather than guess, and ``not_ready_cause`` says whether
            the predictor pod got no node (``unscheduled``), ran and failed
            (``crashed``) or is still ``starting``. Poll
            ``ml.endpoint_status(name)`` to re-check a still-starting endpoint.
        """
        args: dict[str, Any] = {
            k: v
            for k, v in {
                "capability_name": capability_name,
                "code": code,
                "code_uri": code_uri,
                "code_sha256": code_sha256,
                "model_uri": model_uri,
                "model_name": model_name,
                "input_schema": input_schema,
                "output_schema": output_schema,
                "kind": kind,
                "sample_input": sample_input,
                "framework": framework if model_uri else None,
                "resources": resources or {},
            }.items()
            if v is not None
        }
        deployment = _parse_structured_response(
            self._invoker.invoke("roots-mlops-training_Deploy", args)
        )
        endpoint_name = (
            deployment.get("endpoint_name") if isinstance(deployment, dict) else None
        )
        if endpoint_name:
            readiness = self._wait_for_endpoint_ready(endpoint_name)
            deployment.update(readiness)
        return deployment

    def endpoint_status(self, endpoint_name: str) -> dict[str, Any]:
        """Check a serving endpoint's readiness.

        Returns ``{endpoint_name, status, ready, url, status_reason,
        status_message}`` where ``status`` is READY/PENDING/FAILED/UNKNOWN. Use
        this to re-check an endpoint that ``ml.deploy`` handed back as not-ready
        yet, or to confirm one is live before predicting. On a not-ready
        endpoint ``status_message`` is the actual cause.
        """
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-kserve_GetEndpoint", {"endpoint_name": endpoint_name}
            )
        )

    def _wait_for_endpoint_ready(self, endpoint_name: str) -> dict[str, Any]:
        """Poll GetEndpoint until READY (or timeout), emitting progress.

        Runs in the sandbox worker thread — ``time.sleep`` blocks only this
        thread, like the training wait. A lookup error is treated as "still
        pending" (the ISVC may not be visible for a beat after create). Stops
        early, not ready and with ``stopped`` set, once ``should_stop`` says so;
        the endpoint is left for the caller to delete. Returns the fields
        ``deploy`` merges onto its result.
        """
        start = time.monotonic()
        deadline = start + self._endpoint_ready_timeout_s
        attempt = 0
        status = "PENDING"
        last: dict[str, Any] = {}
        lookup_failures = 0
        last_error = ""
        while True:
            try:
                last = self.endpoint_status(endpoint_name)
                status = (
                    last.get("status", "PENDING")
                    if isinstance(last, dict)
                    else "PENDING"
                )
                lookup_failures = 0
            except Exception as e:  # noqa: BLE001 — ISVC may not be visible yet
                lookup_failures += 1
                last_error = str(e)
                # First miss is likely the post-create visibility gap (debug); a
                # run of them means roots-mlops-kserve is unreachable — make it visible.
                log = logger.debug if lookup_failures == 1 else logger.warning
                log(
                    f"endpoint_status({endpoint_name}) lookup failed "
                    f"({lookup_failures}/{_MAX_ENDPOINT_LOOKUP_FAILURES}): {e}"
                )
                status = "PENDING"
                if lookup_failures >= _MAX_ENDPOINT_LOOKUP_FAILURES:
                    return {
                        "ready": False,
                        "endpoint_status": "UNKNOWN",
                        "status_message": (
                            "could not reach roots-mlops-kserve to check the endpoint: "
                            f"{last_error}"
                        ),
                        "note": (
                            f"Gave up after {_MAX_ENDPOINT_LOOKUP_FAILURES} "
                            "consecutive failed status lookups for "
                            f"{endpoint_name}. roots-mlops-kserve may be absent, denied, "
                            "or erroring — this is not a model problem. Check the "
                            f"server, then poll ml.endpoint_status('{endpoint_name}')."
                        ),
                    }
            if isinstance(last, dict) and last.get("ready"):
                return {
                    "ready": True,
                    "endpoint_status": "READY",
                    "url": last.get("url", ""),
                }
            now = time.monotonic()
            if now >= deadline:
                message = (
                    last.get("status_message", "") if isinstance(last, dict) else ""
                )
                cause = last.get("not_ready_cause") if isinstance(last, dict) else None
                return {
                    "ready": False,
                    "endpoint_status": status,
                    "status_message": message,
                    "not_ready_cause": cause,
                    "note": (
                        f"Endpoint {endpoint_name} was not READY after "
                        f"{int(now - start)}s. It may still be starting — poll "
                        f"ml.endpoint_status('{endpoint_name}'). If it stays "
                        "not-ready, status_message is the cause (commonly the "
                        "model artifact failed to load); fix that and redeploy."
                    ),
                }
            if self._should_stop is not None and self._should_stop():
                return {
                    "ready": False,
                    "endpoint_status": status,
                    "stopped": True,
                    "status_message": (
                        f"stopped before endpoint {endpoint_name} was ready"
                    ),
                }
            # No raw status word here: a starting predictor reports Ready=False,
            # which parses to FAILED — "endpoint failed … polling until ready"
            # would be alarming and wrong. Genuine failure is reported at timeout.
            self._invoker.publish_status(
                f"Deploying to a serving endpoint — {int(now - start)}s elapsed. "
                "Pulling the predictor image and starting the model server; "
                "polling until it's ready…"
            )
            time.sleep(self._poll_sleep_s(attempt))
            attempt += 1

    def job_status(self, job_id: str) -> dict[str, Any]:
        """Check a training job's status.

        Returns ``{job_id, status, started_at, completed_at, error}``, where
        ``status`` is one of Pending/Running/Succeeded/Failed. On **Succeeded**
        it also carries ``model_name``, ``run_id`` and ``model_uri``, the
        exact version the job registered — pass that ``model_uri`` straight
        to :meth:`deploy` — or ``model_error`` when the job registered no
        model, ``training_image`` (``image``, ``image_id``) or
        ``training_image_error``, ``holdout`` (``location``, ``bytes``) or
        ``holdout_error``, and ``environment`` (``release``,
        ``python_version``, ``sklearn_version``, ``packages_sha256``) or
        ``environment_error``. On Failed it carries a ``log_tail``. While the pod
        has not started it is Pending with a ``pending_reason``, such as no
        node having room for it.

        This is how a job that outlived ``train``'s inline wait is finished: poll
        until Succeeded, then deploy the ``model_uri`` it hands back.
        """
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-training_GetTrainingJobStatus", {"job_id": job_id}
            )
        )

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        """Cancel a training job and delete its pod.

        Use for a job you no longer need. A job that already finished is
        reported as not found.
        """
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-training_CancelTrainingJob", {"job_id": job_id}
            )
        )

    def endpoints(self) -> dict[str, Any]:
        """List active serving endpoints."""
        return self._invoker.invoke("roots-mlops-kserve_ListEndpoints", {})

    def register_endpoint(
        self,
        deployment: dict[str, Any],
        *,
        description: str,
        instructions: str,
        input_schema: dict[str, Any] | None = None,
        sample_input: dict[str, Any] | None = None,
        eval_metrics: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Register a deployed endpoint as an invokable capability.

        The capability becomes a named MCP tool
        (``roots-mlops-capabilities_{capability_name}``) scoped to the calling
        workspace. Later turns and saved scripts see it like any other
        roots tool; its description and input schema teach callers how
        to use it.

        The capability's ``name`` is already in ``deployment`` — the
        agent picked it once at ``ml.deploy()`` time. The
        platform validates that the deployment is complete and every
        structural identifier is consistent before persisting.

        The server runs a register-time smoke call using a sample
        derived from ``input_schema``. If KServe rejects the sample,
        the registration fails loudly rather than shipping a broken
        capability.

        Args:
            deployment: The dict returned by ``ml.deploy()``.
                Must contain ``capability_name``, ``endpoint_name``,
                ``model_name``, ``input_schema``, and
                ``output_schema``. Every one flows through unchanged.
            description: 2–4 sentences on what the capability predicts.
            instructions: Plain-text guidance following the canonical
                ``## Data sources`` / ``## Preprocessing`` /
                ``## Invocation`` / ``## Caveats`` structure.
            input_schema: Optional override. Defaults to
                ``deployment["input_schema"]``; supply a copy here only
                to enrich with per-field ``description`` strings. Shape
                must stay compatible with the deployed endpoint — the
                server verifies by comparing property names and types.
            sample_input: Override for the register-time smoke sample (string
                enums, specific tensor ranks, real blobs). Required when
                ``input_schema`` takes a dataset handle.
            eval_metrics: Optional post-deployment holdout metrics the
                caller measured on the deployed endpoint (e.g.
                ``{"accuracy": 0.91, "f1": 0.88}``). Stored on the
                capability row for downstream consumers — distinct from
                MLflow training metrics on the model artifact.

        Re-registration under the same capability name replaces the active
        entry and keeps the previous one as a retired version — the natural
        flow when a model is retrained. ``eval_metrics`` carries over only
        while the endpoint and model are unchanged. A new
        endpoint is smoke-tested before it replaces the old one, and the old
        endpoint is then torn down unless another capability still uses it.
        When it is kept, or could not be removed, ``replaced_endpoint_warning``
        says why. Delete it yourself only if that warning says it must be
        deleted.

        Returns:
            Dict with capability_id, name, workspace_id, endpoint_name,
            status, created (False for a re-registration), version (the
            active version's number), discoverable, and
            (on success) smoke_test; replaced_endpoint when a retrain moved
            the capability to a new endpoint, and replaced_endpoint_warning
            when that endpoint was kept or could not be removed. When
            ``discoverable`` is false the publish to the gateway did not land
            and a ``discoverability_warning`` explains why — call
            ``register_endpoint`` again with the same arguments to republish.
        """
        args = _registration_args(
            deployment,
            description=description,
            instructions=instructions,
            input_schema=input_schema,
            sample_input=sample_input,
        )
        if eval_metrics is not None:
            args["eval_metrics"] = eval_metrics
        return _parse_structured_response(
            self._invoker.invoke("roots-mlops-capabilities_RegisterCapability", args)
        )

    def register_candidate(
        self,
        deployment: dict[str, Any],
        *,
        description: str,
        instructions: str,
        provenance: dict[str, Any],
        input_schema: dict[str, Any] | None = None,
        sample_input: dict[str, Any] | None = None,
        eval_metrics: dict[str, float] | None = None,
        dataset_ids: list[str] | None = None,
        rolled_back_from: int | None = None,
        rollback_reason: str | None = None,
    ) -> dict[str, Any]:
        """Register a deployed endpoint as a candidate version of a capability.

        The endpoint is smoke-tested and recorded, and the active version keeps
        serving. The candidate serves only once ``evaluate_version`` has scored
        it and ``publish_version`` has published it.

        Args:
            deployment: The dict returned by ``ml.deploy()``, as for
                ``register_endpoint``.
            description: What the capability predicts.
            instructions: How to call it, in the canonical sections.
            provenance: ``{artifacts: deployment["artifacts"], training:
                {run_id, model_uri, training_image, environment, dataset}}``
                from the deploy and the training result, passed through as
                they were reported. Leave ``training`` out for code only.
            input_schema: Override of ``deployment["input_schema"]``.
            sample_input: Override of the smoke-test sample.
            eval_metrics: Holdout metrics the caller measured, stored on the
                version as reported. Its evaluation takes precedence.
            dataset_ids: The datasets the capability was trained on.
            rolled_back_from: The earlier version this candidate restores.
                Requires ``rollback_reason``.
            rollback_reason: Why it is restored. Requires ``rolled_back_from``.

        Returns:
            Dict with status ("candidate"), name, capability_id, version_id,
            version, schema ({hash, change: new, none, compatible or breaking,
            reasons}), smoke_test and provenance_missing (the fields publishing
            needs that were not recorded).

        Raises:
            SDKToolError: With code ``CAPABILITY_NOT_EVALUABLE`` and nothing
                recorded, for an endpoint ``evaluate_version`` could never score
                (an input that is a dataset handle); register it with
                ``register_endpoint`` instead.
        """
        args = _registration_args(
            deployment,
            description=description,
            instructions=instructions,
            input_schema=input_schema,
            sample_input=sample_input,
        )
        optional = {
            "eval_metrics": eval_metrics,
            "dataset_ids": dataset_ids,
            "rolled_back_from": rolled_back_from,
            "rollback_reason": rollback_reason,
        }
        args.update({
            key: value for key, value in optional.items() if value is not None
        })
        args["candidate"] = True
        args["provenance"] = provenance
        return _parse_structured_response(
            self._invoker.invoke("roots-mlops-capabilities_RegisterCapability", args)
        )

    def list_versions(self, name: str) -> list[dict[str, Any]]:
        """Every version of a capability, newest first.

        Args:
            name: Capability name.

        Returns:
            One dict per version: version, state (candidate, active, failed or
            retired), info (what was registered), evaluation and provenance.

        Raises:
            RuntimeError: Roots returned something other than a list.
        """
        versions = _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-capabilities_ListCapabilityVersions", {"name": name}
            )
        )
        # The invoker hands a list result back as {"items": [...]}.
        if isinstance(versions, dict) and isinstance(versions.get("items"), list):
            versions = versions["items"]
        if not isinstance(versions, list):
            raise RuntimeError(f"could not read the versions of {name!r}: {versions!r}")
        return versions

    def evaluate_version(
        self,
        name: str,
        version: int,
        *,
        holdout_location: str,
        primary_metric: str,
        target: str | None = None,
    ) -> dict[str, Any]:
        """Score a candidate version's endpoint on its training Job's holdout.

        Roots invokes the endpoint on the held-out rows and records the score
        once; publishing needs it.

        Args:
            name: Capability name.
            version: Candidate version number from ``register_candidate``.
            holdout_location: ``holdout["location"]`` from ``ml.train()``.
            primary_metric: accuracy, balanced_accuracy, f1_macro,
                f1_weighted, r2, mae, rmse or anomaly_rate.
            target: Label column; omit for anomaly_rate.

        Returns:
            Dict with name, version and evaluation (endpoint_name,
            holdout_location, target, primary_metric, metric_value,
            baseline_value, rows, evaluated_at).
        """
        args: dict[str, Any] = {
            "name": name,
            "version": version,
            "holdout_location": holdout_location,
            "primary_metric": primary_metric,
        }
        if target is not None:
            args["target"] = target
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-capabilities_EvaluateCapabilityVersion", args
            )
        )

    def publish_version(self, name: str, version: int) -> dict[str, Any]:
        """Publish an evaluated candidate, so the capability's tool serves it.

        Publishing the active version again republishes its tool to the
        gateway.

        Args:
            name: Capability name.
            version: Candidate version number.

        Returns:
            Dict with status, name, capability_id, version_id, version,
            endpoint_name, evaluation, discoverable, published_by, and when
            it replaced a version: schema, replaced ({version, endpoint_name,
            evaluation}), replaced_endpoint_drain_seconds and regression
            ({metric, previous, current, worse}, or None when the two
            evaluations cannot be compared).
        """
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-capabilities_PublishCapabilityVersion",
                {"name": name, "version": version},
            )
        )

    def delete_capability(self, name: str) -> dict[str, Any]:
        """Delete a registered capability.

        Removes the capability row, unregisters the MCP tool, and drops the
        Xylem passthrough entry (retried; the ``dropped_from_gateway`` field
        reports whether the drop landed, and a ``dropped_from_gateway_warning``
        flags when it did not). Also deletes the KServe endpoint behind it,
        unless another capability uses it (``endpoint_warning`` says so).
        """
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-capabilities_DeleteCapability", {"name": name}
            )
        )

    def delete_endpoint(self, endpoint_name: str) -> dict[str, Any]:
        """Tear down a KServe serving endpoint that no capability uses.

        Use this to clean up an endpoint you deployed for testing/iteration
        but are NOT keeping — e.g. a throwaway model you deployed to evaluate
        on the endpoint, or a losing model from a bake-off. Leaving unkept
        endpoints running wastes cluster CPU/memory. An endpoint a capability
        serves from is refused; deleting that capability removes its endpoint.
        """
        return _parse_structured_response(
            self._invoker.invoke(
                "roots-mlops-capabilities_DeleteEndpoint",
                {"endpoint_name": endpoint_name},
            )
        )

    def invoke_capability(
        self,
        name: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Invoke a registered capability with a feature payload.

        Forwards ``payload`` to the capability's backing KServe predictor.
        Typical use: exercising a capability you just registered
        (holdout evaluation, smoke tests) or scoring a single row
        ad-hoc during analysis. For batch scoring against large
        datasets, read the capability's ``instructions`` and emit the
        preprocessing + invocation into the right substrate (Spark
        UDF, DuckDB, etc.) instead of looping this method.

        Args:
            name: Registered capability name. The qualified MCP tool
                name is ``roots-mlops-capabilities_{name}``.
            payload: JSON-serialisable dict matching the capability's
                registered ``input_schema``.

        Returns:
            The predictor's JSON response (``{"predictions": [...]}``
            for KServe's v1 protocol).
        """
        return _parse_structured_response(
            self._invoker.invoke(f"roots-mlops-capabilities_{name}", payload)
        )

    # Note: ``roots-mlops-training_DeployRegisteredModel`` intentionally isn't

    def experiments(self, max_results: int = 50) -> dict[str, Any]:
        """List MLflow experiments in this workspace."""
        return self._invoker.invoke(
            "roots-mlops-training_ListExperiments", {"max_results": max_results}
        )

    def experiment(self, name: str) -> dict[str, Any]:
        """Get one MLflow experiment by name or ID."""
        return self._invoker.invoke(
            "roots-mlops-training_GetExperiment", {"experiment": name}
        )

    def runs(self, experiment: str, max_results: int = 20) -> dict[str, Any]:
        """List runs in an experiment (most recent first)."""
        return self._invoker.invoke(
            "roots-mlops-training_ListRuns",
            {"experiment": experiment, "max_results": max_results},
        )

    def run(self, run_id: str) -> dict[str, Any]:
        """Get one MLflow run by ID (params, metrics, tags)."""
        return self._invoker.invoke("roots-mlops-training_GetRun", {"run_id": run_id})

    def models(self, max_results: int = 50) -> dict[str, Any]:
        """List registered models in this workspace."""
        return self._invoker.invoke(
            "roots-mlops-training_ListRegisteredModels", {"max_results": max_results}
        )

    def model(self, model_name: str) -> dict[str, Any]:
        """Get one registered model and its versions."""
        return self._invoker.invoke(
            "roots-mlops-training_GetRegisteredModel", {"model_name": model_name}
        )

    def metrics(
        self, model_name: str | None = None, *, job_id: str | None = None
    ) -> dict[str, Any]:
        """Get MLflow metrics for a trained model (F1, precision, recall, etc.).

        Call after ml.job_status(job_id) reports "Succeeded". With a job_id,
        returns the metrics of the run behind the model version that job
        registered; with a model_name, those of the model's latest
        registered version.

        Args:
            model_name: The model_name from ml.train()'s result. Exactly one
                of model_name/job_id is required.
            job_id: The job_id from ml.train() or ml.job_status(). Exactly one
                of model_name/job_id is required.
        """
        if bool(model_name) == bool(job_id):
            raise ValueError("ml.metrics: pass exactly one of model_name or job_id.")
        args: dict[str, Any] = {}
        if model_name:
            args["model_name"] = model_name
        else:
            args["job_id"] = job_id
        return _parse_structured_response(
            self._invoker.invoke("roots-mlops-training_GetTrainingMetrics", args)
        )


def _registration_args(
    deployment: dict[str, Any],
    *,
    description: str,
    instructions: str,
    input_schema: dict[str, Any] | None,
    sample_input: dict[str, Any] | None,
) -> dict[str, Any]:
    """RegisterCapability's arguments for a deployment from ``ml.deploy()``.

    Raises:
        TypeError: If ``deployment`` is not a dict.
        ValueError: If it names no capability.
    """
    if not isinstance(deployment, dict):
        raise TypeError(
            "register_endpoint expects the dict returned by "
            "ml.deploy() as the first argument"
        )
    capability_name = deployment.get("capability_name")
    if not capability_name:
        raise ValueError(
            "deployment is missing 'capability_name' — did you call "
            "ml.deploy() with capability_name=...?"
        )
    # Platform-determined fields flow through byte-for-byte. ``kind``
    # is chosen at train-and-deploy time (sklearn → tabular, etc.)
    # and travels on the deployment dict so agents don't have to
    # reason about transports.
    args: dict[str, Any] = {
        "name": capability_name,
        "description": description,
        "instructions": instructions,
        "endpoint_name": deployment.get("endpoint_name", ""),
        "model_name": deployment.get("model_name", ""),
        "input_schema": (
            input_schema
            if input_schema is not None
            else (deployment.get("input_schema") or {})
        ),
        "output_schema": deployment.get("output_schema") or {},
        "kind": deployment.get("kind", "tabular"),
    }
    # ``sample_input`` is an override for the register-time smoke
    # fixture. The transport synthesises a placeholder from
    # ``input_schema`` by default; supply this override when the
    # signature can't capture a value constraint (string enums,
    # specific tensor ranks, valid blobs).
    if sample_input is not None:
        args["sample_input"] = sample_input
    elif deployment.get("sample_input") is not None:
        args["sample_input"] = deployment["sample_input"]
    model_uri = deployment.get("model_uri")
    if model_uri:
        args["model_ref"] = model_uri
    return args

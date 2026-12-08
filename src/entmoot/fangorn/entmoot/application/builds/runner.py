"""Runs a BuildSpec to a registered capability, without an LLM."""

from __future__ import annotations

import asyncio
import math
import re
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.domain.models.build import (
    BuildCompleted,
    BuildFailed,
    BuildSpec,
    BuildStage,
    TaskType,
    inference_script_name,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SDKToolError,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import (
    MLNamespace,
    TrainingJobFailed,
    TrainingStopped,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.scripts import ScriptsNamespace
from fangorn.heartwood.exceptions.codes import EndpointNotReadyCause, ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces.local_tools import ILocalToolHandler
    from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway
    from fangorn.heartwood.utils.context import RequestContext

# Matches the chat sandbox's per-call budget for effectful tools.
_CALL_TIMEOUT_S = 300.0
_POLL_INTERVAL_S = 10.0


_CANCELLED = "the build was cancelled"


class _StepFailed(Exception):
    """A step returned normally but cannot hand the next step what it needs.

    ``cluster`` marks a failure the cluster caused rather than the spec. Only
    the step that fails knows which it was, so any other exception is the
    spec's: roots refusing it, or the code it carries raising.
    """

    def __init__(
        self, message: str, log_tail: str | None = None, *, cluster: bool = False
    ) -> None:
        super().__init__(message)
        self.log_tail = log_tail
        self.cluster = cluster


def _stop_if(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise _StepFailed(_CANCELLED)


# The training code logs the same metric for a random-guess model under this
# prefix. Tasks with labels have one; anomaly detection and compute do not.
_BASELINE_PREFIX = "baseline_"
_BASELINED_TASKS = frozenset({TaskType.CLASSIFICATION, TaskType.REGRESSION})

# What the candidate's provenance takes from the training result.
_TRAINING_PROVENANCE = (
    "run_id",
    "model_uri",
    "training_image",
    "environment",
    "dataset",
)
# Interface changes publishing accepts; a breaking one stops the build first.
_PUBLISHABLE_CHANGES = frozenset({"new", "none", "compatible"})
_VERSIONED_NAME = re.compile(r"(?P<base>.+)_v(?P<number>\d+)")


def _logged(metrics: dict[str, Any], name: str | None) -> float:
    """A metric the training run logged, or the step failure naming what it did log."""
    value = metrics.get(name)
    if not isinstance(value, (int, float)):
        logged = ", ".join(sorted(metrics)) or "none"
        raise _StepFailed(
            f"the training run logged no {name!r} metric (logged: {logged})"
        )
    return float(value)


class BuildRunner:
    """Trains, evaluates, deploys and registers the capability a spec describes.

    A trained model whose Job wrote a holdout is registered as a candidate with
    the provenance roots-mlops-training reported, scored by roots on that holdout, and
    published. Anything else (code, no holdout, a model roots refuses as a
    candidate because it cannot score it on holdout rows) is registered as the
    active version directly.

    Drives roots through the sandbox ``ml`` namespace, so a build makes the same
    calls an agent would. Those calls block on a sync bridge to the event loop,
    so each build runs on a thread of its own: a build sleeps for most of its
    life, and parking that in the loop's shared executor would starve its other
    users, such as DNS resolution.

    Args:
        gateway: Tool gateway the calls go through.
        train_timeout_s: How long to wait for the training Job.
        deploy_timeout_s: How long to wait for the endpoint to become ready.
        poll_interval_s: Seconds between status checks.
        local_tools: Serves the script verbs in-process. Without it a spec's
            inference script cannot be saved, and the build says so.
    """

    def __init__(
        self,
        gateway: IToolGateway,
        *,
        train_timeout_s: float,
        deploy_timeout_s: float,
        poll_interval_s: float = _POLL_INTERVAL_S,
        local_tools: ILocalToolHandler | None = None,
    ) -> None:
        self._gateway = gateway
        self._train_timeout_s = train_timeout_s
        self._deploy_timeout_s = deploy_timeout_s
        self._poll_interval_s = poll_interval_s
        self._local_tools = local_tools

    async def run(
        self,
        build_id: str,
        spec: BuildSpec,
        context: RequestContext,
        *,
        is_cancelled: Callable[[], Awaitable[bool]],
    ) -> BuildCompleted | BuildFailed:
        """Execute ``spec`` as ``context``'s principal. Never raises.

        Args:
            build_id: Execution id of the build job.
            spec: The validated build request.
            context: Identity the roots calls run under.
            is_cancelled: Checked before each step and while training runs; a
                cancelled build stops and removes what it created.

        Returns:
            The registered capability, or the step that failed and why.
        """
        loop = asyncio.get_running_loop()
        # Set when the awaiting task is cancelled, which leaves the build's
        # stored status untouched, so the thread stops without asking it.
        abandoned = threading.Event()

        def cancelled() -> bool:
            if abandoned.is_set():
                return True
            future = asyncio.run_coroutine_threadsafe(is_cancelled(), loop)
            return future.result(timeout=_CALL_TIMEOUT_S)

        invoker = SDKToolInvoker(
            self._gateway,
            loop,
            timeout=_CALL_TIMEOUT_S,
            request_context=context,
            local_tools=self._local_tools,
            # A script the build saves records the build as its source.
            response_id=build_id,
        )
        ml = MLNamespace(
            invoker,
            poll_interval_s=self._poll_interval_s,
            # The training budget is the patience limit passed to train().
            poll_timeout_s=math.inf,
            endpoint_ready_timeout_s=self._deploy_timeout_s,
            should_stop=cancelled,
        )
        scripts = ScriptsNamespace(invoker)
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="build")
        try:
            return await loop.run_in_executor(
                pool, self._execute, ml, scripts, build_id, spec, cancelled
            )
        except asyncio.CancelledError:
            abandoned.set()
            raise
        finally:
            pool.shutdown(wait=False)

    def _execute(
        self,
        ml: MLNamespace,
        scripts: ScriptsNamespace,
        build_id: str,
        spec: BuildSpec,
        cancelled: Callable[[], bool],
    ) -> BuildCompleted | BuildFailed:
        stage = BuildStage.TRAIN
        job: dict[str, Any] = {}
        holdout: str | None = None
        model_uri: str | None = None
        metric_value: float | None = None
        baseline_value: float | None = None
        deployment: dict[str, Any] = {}
        registration: dict[str, Any] = {}
        try:
            if spec.task_type is not TaskType.COMPUTE:
                _stop_if(cancelled)
                job = self._train(ml, spec)
                model_uri = job["model_uri"]
                stage = BuildStage.EVALUATE
                metric_value, baseline_value = self._read_metric(
                    ml, job["job_id"], spec
                )
            stage = BuildStage.DEPLOY
            _stop_if(cancelled)
            deployment = self._deploy(ml, spec, model_uri)
            if deployment.get("stopped"):
                raise _StepFailed(_CANCELLED)
            if not deployment.get("ready"):
                # Only a predictor that ran and crashed is the spec's failure.
                # Anything else (no node, an image or artifact still loading, an
                # endpoint that could not be read) is the cluster's: one that
                # hangs without restarting costs the user a reply, which is
                # cheaper than a rebuild on a cluster that cannot run it.
                raise _StepFailed(
                    deployment.get("status_message")
                    or "the endpoint did not become ready",
                    cluster=(
                        deployment.get("not_ready_cause")
                        != EndpointNotReadyCause.CRASHED
                    ),
                )
            stage = BuildStage.REGISTER
            _stop_if(cancelled)
            holdout = _holdout_location(job)
            candidate = (
                self._register_candidate(ml, spec, deployment, job, metric_value)
                if holdout is not None
                else None
            )
            if candidate is None:
                holdout = None
                registration = self._register(ml, spec, deployment, metric_value)
            else:
                stage = BuildStage.PUBLISH
                _stop_if(cancelled)
                registration = self._publish(ml, spec, candidate, holdout, cancelled)
            # A retrain has already replaced the old model, and its tool is
            # already in the gateway, so only a new capability fails here.
            if _created(registration) and not registration.get("discoverable", True):
                raise _StepFailed(
                    registration.get("discoverability_warning")
                    or "the capability did not reach the gateway",
                    cluster=True,
                )
        except Exception as e:  # noqa: BLE001 — every failure becomes a result
            self._discard(ml, spec, deployment, registration)
            return BuildFailed(
                build_id=build_id,
                stage=stage,
                error=str(e),
                log_tail=getattr(e, "log_tail", None),
                cluster=getattr(e, "cluster", False),
            )
        script_id, script_error = self._save_inference_script(scripts, spec)
        return BuildCompleted(
            build_id=build_id,
            capability_name=spec.capability_name,
            capability_id=registration["capability_id"],
            endpoint_name=deployment["endpoint_name"],
            model_uri=model_uri,
            primary_metric=spec.primary_metric,
            metric_value=metric_value,
            baseline_value=baseline_value,
            created=registration.get("created"),
            inference_script_id=script_id,
            inference_script_error=script_error,
            version=registration.get("version"),
            published_via="candidate" if holdout is not None else "direct",
            evaluation=registration.get("evaluation") if holdout else None,
            schema_change=registration.get("schema_change"),
            replaced_version=registration.get("replaced_version"),
            regression=registration.get("regression"),
        )

    def _save_inference_script(
        self, scripts: ScriptsNamespace, spec: BuildSpec
    ) -> tuple[str | None, str | None]:
        """Save the spec's inference script, if it has one.

        This runs after the capability has registered, so it never fails the
        build: the capability is already serving, and tearing it down over a
        script would be worse than saying the script is missing.

        Returns:
            The saved script's id and the reason it was not saved; both None
            when the spec has no script.
        """
        script = spec.recipe.inference_script
        if script is None:
            return None, None
        if self._local_tools is None:
            return None, "no script store is configured for this worker"
        try:
            saved = scripts.write(
                inference_script_name(spec.capability_name),
                script.code,
                params=script.params,
                description=script.description,
            )
        except Exception as e:  # noqa: BLE001 — reported on the result instead
            logger.warning(
                "A build's inference script was not saved",
                capability=spec.capability_name,
                error=str(e),
            )
            return None, str(e)
        return saved.id, None

    def _train(self, ml: MLNamespace, spec: BuildSpec) -> dict[str, Any]:
        """Train and wait for the Job, returning the completed training result."""
        try:
            job = ml.train(
                spec.recipe.training_code,
                capability_name=spec.capability_name,
                dataset_id=spec.dataset_id,
                framework=spec.recipe.framework,
                max_wait_s=self._train_timeout_s,
            )
        except TrainingJobFailed as e:
            # A Job that failed without logging anything never ran the code:
            # its pod was evicted, removed or never started.
            raise _StepFailed(
                e.error or "the training job failed",
                log_tail=e.log_tail,
                cluster=not e.log_tail,
            ) from e
        except TrainingStopped as e:
            raise _StepFailed(_CANCELLED) from e
        if job["status"] == "running":
            # The Job's own deadline is longer than the build's.
            ml.cancel_job(job["job_id"])
            error = (
                f"the training job did not finish within {self._train_timeout_s:.0f}s"
            )
            if job.get("pending_reason"):
                error += f"; its pod never started ({job['pending_reason']})"
            raise _StepFailed(error, cluster=True)
        return job

    @staticmethod
    def _read_metric(
        ml: MLNamespace, job_id: str, spec: BuildSpec
    ) -> tuple[float, float | None]:
        """Read the holdout metric, and require it to beat the random-guess baseline.

        A model that does no better than guessing is never deployed. Anomaly
        detection has no labels, so it has no baseline to beat.

        Returns:
            The metric and its baseline; the baseline is None without labels.
        """
        metrics = ml.metrics(job_id=job_id).get("metrics") or {}
        value = _logged(metrics, spec.primary_metric)
        if spec.task_type not in _BASELINED_TASKS:
            return value, None
        baseline = _logged(metrics, f"{_BASELINE_PREFIX}{spec.primary_metric}")
        # Written as a negation so a NaN score fails rather than passes.
        if not value > baseline:
            raise _StepFailed(
                f"the model's {spec.primary_metric} ({value:.4g}) does not "
                f"beat the random-guess baseline ({baseline:.4g})"
            )
        return value, baseline

    @staticmethod
    def _deploy(
        ml: MLNamespace, spec: BuildSpec, model_uri: str | None
    ) -> dict[str, Any]:
        recipe = spec.recipe
        # BuildService.submit fills a retrain's schemas from its capability.
        missing = [
            f"recipe.{field}"
            for field in ("input_schema", "output_schema")
            if getattr(recipe, field) is None
        ]
        if recipe.input_schema is None or recipe.output_schema is None:
            raise _StepFailed(
                f"the build spec has no {' or '.join(missing)}, so there is no "
                "interface to deploy; submit the build again"
            )
        return ml.deploy(
            recipe.predictor_code,
            model_uri=model_uri,
            capability_name=spec.capability_name,
            input_schema=recipe.input_schema,
            output_schema=recipe.output_schema,
            sample_input=recipe.sample_input,
            framework=recipe.framework,
        )

    @staticmethod
    def _register(
        ml: MLNamespace,
        spec: BuildSpec,
        deployment: dict[str, Any],
        metric_value: float | None,
    ) -> dict[str, Any]:
        """Register the endpoint, republishing once if the gateway missed it.

        The republish registers the same endpoint again, which roots reports as
        an update, so ``created`` always comes from the first call. A republish
        that raises leaves the first response, since that registration stands.
        """
        eval_metrics = _logged_metrics(spec, metric_value)

        def register() -> dict[str, Any]:
            return ml.register_endpoint(
                deployment,
                description=spec.recipe.description,
                instructions=spec.recipe.instructions,
                sample_input=spec.recipe.sample_input,
                eval_metrics=eval_metrics,
            )

        registration = _cluster_if_not_ready(register)
        if registration.get("discoverable", True):
            return registration
        try:
            republished = register()
        except Exception:  # noqa: BLE001 — judged on the first registration
            logger.warning(
                "Republishing a registered capability failed",
                capability=spec.capability_name,
            )
            return registration
        return {**republished, "created": registration.get("created")}

    @staticmethod
    def _register_candidate(
        ml: MLNamespace,
        spec: BuildSpec,
        deployment: dict[str, Any],
        job: dict[str, Any],
        metric_value: float | None,
    ) -> dict[str, Any] | None:
        """Register the endpoint as a candidate, with what it was built from.

        The provenance is what roots-mlops-training reported, passed through unchanged:
        the deploy's artifacts and the training Job's run, model, image,
        environment and dataset. The metric the training run logged is stored
        too, as a direct registration stores it.

        Returns:
            The candidate, or None when roots refused it because it could never
            score it on holdout rows (an input that is a dataset handle), having
            recorded nothing.
        """
        provenance = {
            "artifacts": deployment.get("artifacts"),
            "training": {key: job.get(key) for key in _TRAINING_PROVENANCE},
        }
        try:
            candidate = _cluster_if_not_ready(
                lambda: ml.register_candidate(
                    deployment,
                    description=spec.recipe.description,
                    instructions=spec.recipe.instructions,
                    sample_input=spec.recipe.sample_input,
                    eval_metrics=_logged_metrics(spec, metric_value),
                    provenance=provenance,
                )
            )
        except SDKToolError as e:
            if e.error_code == ErrorCode.CAPABILITY_NOT_EVALUABLE.value:
                return None
            raise
        if not isinstance(candidate.get("version"), int):
            raise _StepFailed("roots did not report the candidate's version")
        return candidate

    @staticmethod
    def _publish(
        ml: MLNamespace,
        spec: BuildSpec,
        candidate: dict[str, Any],
        holdout_location: str,
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        """Evaluate the candidate on the holdout and publish it.

        Nothing is evaluated for a candidate roots would refuse to publish:
        one that breaks the current interface, or lacks the provenance
        publishing needs. A publish the gateway missed is published once more,
        which republishes the same version.

        Returns:
            The publish response, which carries roots' ``regression``, with
            ``created``, ``schema_change`` and ``replaced_version`` added.
        """
        name = candidate.get("name") or spec.capability_name
        version = candidate["version"]
        schema = candidate.get("schema") or {}
        change = schema.get("change")
        if change == "breaking":
            raise _StepFailed(
                _breaking_change_error(name, version, schema.get("reasons") or [])
            )
        missing = candidate.get("provenance_missing") or []
        if missing:
            # The platform records these fields, not the spec, so another
            # build of the same spec would be refused the same way.
            raise _StepFailed(
                f"version {version} of {name!r} was not published: the platform "
                f"did not record the provenance publishing needs "
                f"({', '.join(missing)})",
                cluster=True,
            )
        evaluation = _cluster_if_not_ready(
            lambda: ml.evaluate_version(
                name,
                version,
                holdout_location=holdout_location,
                primary_metric=spec.primary_metric,
                # anomaly_rate takes no label column.
                target=(
                    spec.target
                    if spec.task_type != TaskType.ANOMALY_DETECTION
                    else None
                ),
            )
        ).get("evaluation")
        # Evaluation is the longest step after the deploy, and publishing is what
        # replaces the serving version, so a cancel during it must stop here.
        _stop_if(cancelled)
        published = _cluster_if_not_ready(lambda: ml.publish_version(name, version))
        if not published.get("discoverable", True):
            try:
                again = ml.publish_version(name, version)
            except Exception:  # noqa: BLE001 — judged on the first publish
                logger.warning(
                    "Republishing a published capability version failed",
                    capability=name,
                    version=version,
                )
            else:
                published = {
                    **published,
                    "discoverable": again.get("discoverable", False),
                }
        replaced = published.get("replaced") or {}
        evaluation = published.get("evaluation") or evaluation
        return {
            **published,
            "evaluation": evaluation,
            "created": {"new": True, "none": False, "compatible": False}.get(change),
            "schema_change": change if change in _PUBLISHABLE_CHANGES else None,
            "replaced_version": replaced.get("version"),
        }

    @staticmethod
    def _discard(
        ml: MLNamespace,
        spec: BuildSpec,
        deployment: dict[str, Any],
        registration: dict[str, Any],
    ) -> None:
        """Remove what a failed build created, so it leaves nothing serving.

        The capability is deleted only if roots reports this build created it,
        so a retrain never removes the capability it was retraining. Deleting
        the endpoint of a candidate that was never published discards the
        candidate, and the active version keeps serving.
        """
        _delete(
            ml,
            endpoint_name=deployment.get("endpoint_name"),
            capability_name=spec.capability_name if _created(registration) else None,
        )

    async def discard(self, result: BuildCompleted, context: RequestContext) -> None:
        """Remove what a completed build registered, as ``context``'s principal.

        For a build that finished after its outcome had already been decided
        elsewhere, so the capability it made must not outlive that outcome.
        Only a capability roots says the build created is removed. A retrain is
        kept, since roots has already torn down the endpoint it replaced, and
        so is one whose registration didn't say.
        """
        if result.created is not True:
            logger.warning(
                "Build finished after it had already ended; keeping a "
                "capability it did not report creating",
                build_id=result.build_id,
                capability=result.capability_name,
                created=result.created,
            )
            return
        logger.warning(
            "Build finished after it had already ended; removing its capability",
            build_id=result.build_id,
            capability=result.capability_name,
        )
        loop = asyncio.get_running_loop()
        invoker = SDKToolInvoker(
            self._gateway,
            loop,
            timeout=_CALL_TIMEOUT_S,
            request_context=context,
            local_tools=self._local_tools,
        )

        def remove() -> None:
            # The script calls the capability, so it goes first.
            if result.inference_script_id:
                _delete_script(invoker, result.inference_script_id)
            _delete(
                MLNamespace(invoker),
                endpoint_name=result.endpoint_name,
                capability_name=result.capability_name,
            )

        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="build")
        try:
            await loop.run_in_executor(pool, remove)
        finally:
            pool.shutdown(wait=False)


def _cluster_if_not_ready(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run a capabilities call, marking an endpoint that is not serving as the cluster's.

    Roots reports not ready only when no predictor answered at all because the
    endpoint is missing or not ready. One that answered wrongly, or exists but
    crash-loops, is the spec's, as is every other refusal.
    """
    try:
        return call()
    except SDKToolError as e:
        if e.error_code == ErrorCode.CAPABILITY_NOT_READY.value:
            raise _StepFailed(str(e), cluster=True) from e
        raise


def _logged_metrics(
    spec: BuildSpec, metric_value: float | None
) -> dict[str, float] | None:
    """The training run's primary metric, as RegisterCapability stores it."""
    if spec.primary_metric and metric_value is not None:
        return {spec.primary_metric: metric_value}
    return None


def _holdout_location(job: dict[str, Any]) -> str | None:
    """Where the training Job wrote its holdout; None if it trained or wrote none."""
    holdout = job.get("holdout")
    location = holdout.get("location") if isinstance(holdout, dict) else None
    return location or None


def _breaking_change_error(name: str, version: int, reasons: list[str]) -> str:
    """Why a candidate was not published, and the name to build it under instead."""
    match = _VERSIONED_NAME.fullmatch(name)
    base, number = (match["base"], int(match["number"]) + 1) if match else (name, 2)
    suffix = f"_v{number}"
    suggestion = base[: MAX_CAPABILITY_NAME_LENGTH - len(suffix)] + suffix
    because = "; ".join(reasons) or "roots gave no reason"
    return (
        f"version {version} of {name!r} changes its interface in a way that "
        f"breaks existing callers ({because}), so it was not published and the "
        f"current version keeps serving. Build it under a new name, such as "
        f"{suggestion!r}, or keep the interface compatible."
    )


# Served in-process with no SDK verb, so it cannot come from ``tool_for``.
_DELETE_SCRIPT_TOOL = "entmoot-local_DeleteScript"


def _delete_script(invoker: SDKToolInvoker, script_id: str) -> None:
    """Delete a saved script, best-effort."""
    try:
        invoker.invoke(_DELETE_SCRIPT_TOOL, {"script_id": script_id})
    except Exception:  # noqa: BLE001 — the script is only a convenience
        logger.warning("A build left a script behind", resource=script_id)


def _delete(
    ml: MLNamespace, *, endpoint_name: str | None, capability_name: str | None
) -> None:
    """Delete a capability, or else an endpoint, best-effort.

    Deleting a capability also deletes its endpoint, and an endpoint a
    capability uses cannot be deleted on its own, so the endpoint is deleted
    directly only when there is no capability to delete.
    """
    delete, name = (
        (ml.delete_capability, capability_name)
        if capability_name
        else (ml.delete_endpoint, endpoint_name)
    )
    if not name:
        return
    try:
        delete(name)
    except Exception:  # noqa: BLE001 — the reapers catch what this misses
        logger.warning("A build left a resource behind", resource=name)


def _created(registration: dict[str, Any]) -> bool:
    """Whether roots reports the registration created a new capability.

    Only an explicit ``True`` counts, so a response without the field never
    licenses deleting a capability by name.
    """
    return registration.get("created") is True


__all__ = ["BuildRunner"]

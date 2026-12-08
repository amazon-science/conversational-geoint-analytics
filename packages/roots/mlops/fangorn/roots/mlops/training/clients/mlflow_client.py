"""Async MLflow REST API client.

This client is mostly read-plus-lifecycle. Experiment creation, run
creation, and metric/param writes happen inside the training pod via
the ``mlflow`` Python SDK (autolog + log_model). The server writes only
the run tags that record what the platform saw once the code had
finished (GetTrainingJobStatus: the training image).

Methods retained:

- **Experiments/runs** — get / list / search. Back the agent's audit
  and memory tools (ListExperiments, ListRuns, GetRun). set_run_tags
  backs GetTrainingJobStatus.
- **Model registry** — get / list / latest versions / download URI.
  Back ListRegisteredModels, GetRegisteredModel, and the registered-
  model lookup used by Train and DeployRegisteredModel.
- **transition_model_version_stage** — kept deliberately for the
  upcoming model-lifecycle tool surface (promotion, staging, prod).
- **health_check / close** — lifecycle plumbing.

Earlier wrappers for create_experiment, create_run, create_model_version,
log_param/metric/batch, set_tag, set_registered_model_tag,
delete_registered_model, and update_run were removed when their service
layer was deleted — bring them back via git history if a new tool needs
them.
"""

import httpx

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.models.experiments import Experiment, Run
from fangorn.roots.mlops.training.models.registry import ModelVersion, RegisteredModel

# MLflow answers a missing run or experiment 404 (RESOURCE_DOES_NOT_EXIST) and a
# malformed id 400 (INVALID_PARAMETER_VALUE); both mean "no such thing".
_NOT_FOUND_STATUSES = frozenset({400, 404})


def is_not_found(error: Exception) -> bool:
    """Whether MLflow answered and said the run or experiment does not exist.

    Only an HTTP 400/404 is a real miss; transport failures and server errors
    are not.

    Args:
        error: The exception a lookup on ``MLflowClient`` raised.

    Returns:
        True only when MLflow answered 400/404.
    """
    return (
        isinstance(error, httpx.HTTPStatusError)
        and error.response.status_code in _NOT_FOUND_STATUSES
    )


class MLflowClient:
    """Async client for the MLflow Tracking Server REST API.

    When an auth_token is provided, it is sent as a Bearer token on
    every request — the MLflow auth proxy validates it via Warden.
    """

    def __init__(
        self,
        tracking_uri: str,
        timeout: float = 30.0,
        auth_token: str | None = None,
    ) -> None:
        self._base_url = tracking_uri.rstrip("/")
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"
        self._client = httpx.AsyncClient(
            base_url=f"{self._base_url}/api/2.0/mlflow",
            timeout=timeout,
            headers=headers,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )
        self._auth_token = auth_token

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    # Experiments (read)

    async def get_experiment(self, experiment_id: str) -> Experiment:
        """Get experiment by ID."""
        resp = await self._client.get(
            "/experiments/get", params={"experiment_id": experiment_id}
        )
        resp.raise_for_status()
        return Experiment.from_mlflow(resp.json()["experiment"])

    async def get_experiment_by_name(self, name: str) -> Experiment | None:
        """Get experiment by name. Returns None if not found."""
        resp = await self._client.get(
            "/experiments/get-by-name", params={"experiment_name": name}
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return Experiment.from_mlflow(resp.json()["experiment"])

    async def list_experiments(
        self, max_results: int = 100, view_type: str = "ACTIVE_ONLY"
    ) -> list[Experiment]:
        """List experiments."""
        resp = await self._client.get(
            "/experiments/search",
            params={"max_results": max_results, "view_type": view_type},
        )
        resp.raise_for_status()
        data = resp.json()
        return [Experiment.from_mlflow(e) for e in data.get("experiments", [])]

    # Runs (read)

    async def get_run(self, run_id: str) -> Run:
        """Get run by ID."""
        resp = await self._client.get("/runs/get", params={"run_id": run_id})
        resp.raise_for_status()
        return Run.from_mlflow(resp.json()["run"])

    async def set_run_tags(self, run_id: str, tags: dict[str, str]) -> None:
        """Set tags on a run, finished or not, replacing any of the same key."""
        resp = await self._client.post(
            "/runs/log-batch",
            json={
                "run_id": run_id,
                "tags": [{"key": k, "value": v} for k, v in tags.items()],
            },
        )
        resp.raise_for_status()

    async def search_runs(
        self,
        experiment_ids: list[str],
        filter_string: str = "",
        max_results: int = 100,
        order_by: list[str] | None = None,
    ) -> list[Run]:
        """Search runs across experiments."""
        payload: dict = {
            "experiment_ids": experiment_ids,
            "max_results": max_results,
        }
        if filter_string:
            payload["filter"] = filter_string
        if order_by:
            payload["order_by"] = order_by

        resp = await self._client.post("/runs/search", json=payload)
        resp.raise_for_status()
        return [Run.from_mlflow(r) for r in resp.json().get("runs", [])]

    # Model Registry (read + lifecycle)

    async def get_registered_model(self, name: str) -> RegisteredModel | None:
        """Get a registered model by name. Returns None if not found."""
        resp = await self._client.get("/registered-models/get", params={"name": name})
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return RegisteredModel.from_mlflow(resp.json()["registered_model"])

    async def ensure_registered_model(self, name: str) -> None:
        """Create the registered model if it does not exist (idempotent).

        A training script logs a version under ``FANGORN_MODEL_NAME``. MLflow's
        low-level create-model-version 404s when the registered model does not
        exist yet, so a bake-off that registers its winner via that path fails
        with RESOURCE_DOES_NOT_EXIST. Creating the container up front makes
        registration succeed regardless of which MLflow API the training code
        uses, so a healthy training run is never lost to a registration 404.
        """
        resp = await self._client.post("/registered-models/create", json={"name": name})
        if resp.status_code == 200:
            return
        if resp.status_code in (400, 409) and "ALREADY_EXISTS" in resp.text:
            return
        resp.raise_for_status()

    async def list_registered_models(
        self, max_results: int = 100
    ) -> list[RegisteredModel]:
        """List registered models."""
        resp = await self._client.get(
            "/registered-models/search",
            params={"max_results": max_results},
        )
        resp.raise_for_status()
        return [
            RegisteredModel.from_mlflow(m)
            for m in resp.json().get("registered_models", [])
        ]

    async def get_latest_versions(
        self, name: str, stages: list[str] | None = None
    ) -> list[ModelVersion]:
        """Get latest model versions, optionally filtered by stage."""
        payload: dict = {"name": name}
        if stages:
            payload["stages"] = stages
        resp = await self._client.post(
            "/registered-models/get-latest-versions", json=payload
        )
        resp.raise_for_status()
        return [
            ModelVersion.from_mlflow(v) for v in resp.json().get("model_versions", [])
        ]

    async def search_model_versions(
        self,
        filter_string: str,
        max_results: int = 100,
        order_by: list[str] | None = None,
    ) -> list[ModelVersion]:
        """Search model versions, e.g. ``name = '<model>'``. One page only."""
        params: dict = {"filter": filter_string, "max_results": max_results}
        if order_by:
            params["order_by"] = order_by
        resp = await self._client.get("/model-versions/search", params=params)
        resp.raise_for_status()
        return [
            ModelVersion.from_mlflow(v) for v in resp.json().get("model_versions", [])
        ]

    async def get_model_version(self, name: str, version: str) -> ModelVersion | None:
        """Get a single model version by name and version. None if not found.

        Do not treat the version's ``source`` as a storage location.
        Measured against ``mlflow==3.13``, ``source`` is a logged-model
        *reference* of the form ``models:/m-<id>`` — not an ``s3://`` path,
        and therefore never usable as a KServe ``storageUri``. Older
        registries did record an S3 path here, so the deploy-path resolver
        keeps it as a *fallback* candidate behind
        :meth:`get_model_version_download_uri` and verifies whatever it
        gets (see ``services.artifact_probe``).
        """
        resp = await self._client.get(
            "/model-versions/get",
            params={"name": name, "version": version},
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return ModelVersion.from_mlflow(resp.json()["model_version"])

    async def get_model_version_download_uri(self, name: str, version: str) -> str:
        """Get the S3 download URI for a model version's artifacts.

        Measured against ``mlflow==3.13`` with an S3 artifact root, this
        returns the logged-model path (``.../models/m-<id>/artifacts``) —
        the populated one — which makes it the best first candidate for a
        KServe ``storageUri``. It is still only a *candidate*: on other
        registry versions it can return the legacy run-artifact path
        (``.../<run-id>/artifacts/model``), which is empty when the model
        was logged as an MLflow 3 logged model. Both shapes are valid
        ``s3://`` URIs and cannot be told apart without looking in the
        bucket, so callers must verify (see ``services.artifact_probe``)
        rather than trust this as ground truth.
        """
        resp = await self._client.get(
            "/model-versions/get-download-uri",
            params={"name": name, "version": version},
        )
        resp.raise_for_status()
        return resp.json().get("artifact_uri", "")

    async def transition_model_version_stage(
        self, name: str, version: str, stage: str
    ) -> ModelVersion:
        """Transition a model version between lifecycle stages.

        Stages follow the MLflow convention: ``None`` (default),
        ``Staging``, ``Production``, ``Archived``. Calling this with
        ``archive_existing_versions=True`` moves any current occupant
        of the target stage to ``Archived`` — the common case when a
        new version replaces the active one.

        Not reached by any agent-facing tool today; retained so this
        wrapper covers MLflow's full model-stage API.
        """
        resp = await self._client.post(
            "/model-versions/transition-stage",
            json={
                "name": name,
                "version": version,
                "stage": stage,
                "archive_existing_versions": True,
            },
        )
        resp.raise_for_status()
        return ModelVersion.from_mlflow(resp.json()["model_version"])

    async def health_check(self) -> bool:
        """Check if MLflow tracking server is healthy."""
        try:
            resp = await self._client.get("/health")
            return resp.status_code == 200
        except Exception:
            logger.debug("MLflow health check failed")
            return False

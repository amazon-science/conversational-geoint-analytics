"""What a capability version was built from and runs on, and what publishing needs.

A candidate's provenance is recorded once, at registration. The caller passes
what roots-mlops-training reported (Deploy's artifacts; the training Job's run, image,
environment and dataset); this server adds what it reads itself (the serving
images of the candidate's endpoint, the exact model Deploy stamped on it, and
its own release). ``missing_fields`` is
the publish rule; it is independent of the store, the cluster and MCP.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ServedArtifact(BaseModel):
    """Files an endpoint serves, written once under ``uri``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    uri: str
    sha256: str | None = Field(
        default=None, description="Predictor code: SHA-256 of its file manifest"
    )
    model_uri: str | None = Field(
        default=None, description="A model: the exact models:/<name>/<version>"
    )
    framework: str | None = Field(
        default=None, description="A bare model: the KServe runtime serving it"
    )


class CapabilityArtifacts(BaseModel):
    """Deploy's ``artifacts``: predictor code, a model, or both."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    code: ServedArtifact | None = None
    model: ServedArtifact | None = None


class ContainerImage(BaseModel):
    """An image and the digest the node pulled for it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    image: str = ""
    image_id: str = ""


class RunEnvironment(BaseModel):
    """GetTrainingJobStatus's ``environment``: what the run recorded."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    release: str | None = None
    python_version: str | None = None
    sklearn_version: str | None = None
    packages_sha256: str | None = None


class TrainingDatasetRecord(BaseModel):
    """Train's ``dataset``: what the training Job read."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str | None = None
    location: str | None = None
    manifest_sha256: str | None = None
    manifest_uri: str | None = None


class TrainingProvenance(BaseModel):
    """The training run behind a model, as roots-mlops-training reported it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    run_id: str | None = None
    model_uri: str | None = None
    training_image: ContainerImage | None = None
    environment: RunEnvironment | None = None
    dataset: TrainingDatasetRecord | None = None


class ServingImage(ContainerImage):
    """One container serving the candidate's endpoint."""

    container: str


class CapabilityProvenance(BaseModel):
    """A version's provenance, written once when it is registered."""

    model_config = ConfigDict(frozen=True)

    artifacts: CapabilityArtifacts | None = None
    training: TrainingProvenance | None = None
    # Read by this server from the endpoint's ready pods.
    serving_images: list[ServingImage] = Field(default_factory=list)
    # Read by this server from the endpoint: the exact model Deploy served.
    served_model_uri: str | None = None
    # FANGORN_RELEASE of the platform that registered the version.
    release: str | None = None


def missing_fields(provenance: CapabilityProvenance | None) -> list[str]:
    """Name every field publishing needs that ``provenance`` lacks.

    Every version needs its artifacts, the serving image digests and the
    release. One that serves a model also needs the training run behind the
    model the endpoint actually serves (as this server read it): run, model
    version, training image digest, release, Python version, package-list
    SHA-256 and the manifest of the data it read. Predictor code needs its
    SHA-256. The framework version is recorded when the run has one, not
    required, since only some frameworks are installed in a training image.

    Returns:
        Dotted field names, empty when the version can be published.
    """
    if provenance is None:
        return ["provenance"]
    missing: list[str] = []
    if not provenance.release:
        missing.append("release")
    if not provenance.serving_images or not all(
        image.image_id for image in provenance.serving_images
    ):
        missing.append("serving_images")
    artifacts = provenance.artifacts
    if artifacts is None or (artifacts.code is None and artifacts.model is None):
        missing.append("artifacts")
        return missing
    if artifacts.code is not None and not artifacts.code.sha256:
        missing.append("artifacts.code.sha256")
    if artifacts.model is None:
        return missing
    served = provenance.served_model_uri
    if not served:
        missing.append("served_model_uri")
    elif artifacts.model.model_uri != served:
        missing.append("artifacts.model.model_uri (not the model the endpoint serves)")
    missing.extend(_missing_training(provenance.training, served))
    return missing


def _missing_training(
    training: TrainingProvenance | None, served_model_uri: str | None
) -> list[str]:
    """The training fields a model-backed version lacks."""
    if training is None:
        return ["training"]
    environment = training.environment or RunEnvironment()
    dataset = training.dataset or TrainingDatasetRecord()
    required = {
        "training.run_id": training.run_id,
        "training.model_uri": training.model_uri,
        "training.training_image.image_id": (
            training.training_image.image_id if training.training_image else None
        ),
        "training.environment.release": environment.release,
        "training.environment.python_version": environment.python_version,
        "training.environment.packages_sha256": environment.packages_sha256,
        "training.dataset.manifest_sha256": dataset.manifest_sha256,
    }
    missing = [name for name, value in required.items() if not value]
    if (
        training.model_uri
        and served_model_uri
        and (training.model_uri != served_model_uri)
    ):
        missing.append("training.model_uri (not the model the endpoint serves)")
    return missing


__all__ = [
    "CapabilityArtifacts",
    "CapabilityProvenance",
    "ContainerImage",
    "RunEnvironment",
    "ServedArtifact",
    "ServingImage",
    "TrainingDatasetRecord",
    "TrainingProvenance",
    "missing_fields",
]

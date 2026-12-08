"""Model dimensional capability."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from fangorn.heartwood.models.dimensions.base import DimensionInfo, Hint


class ModelInfo(DimensionInfo):
    """Model dimension — trained ML artifact metadata.

    Describes a single trained model run catalogued as a
    ``WorkspaceObject``. The weights live in blob storage (MLflow)
    referenced by ``run_id``; what's catalogued here is the structural
    metadata needed to find, compare, and deploy it.

    Fields split along the standard dimension pattern:

    - **``Hint`` (structural identifiers).** ``framework``,
      ``runtime_image``, ``registered_model_name``, ``experiment_id``,
      ``run_id``. Persisted to Xylem's JSONB so catalogue queries can
      filter models without reaching into MLflow. ``run_id`` is the
      blob pointer to the artifact itself; ``registered_model_name``
      is the lineage identifier that binds successive training runs.
    - **Dense (data-derived).** ``input_schema``, ``output_schema``,
      ``metrics``. Sourced on demand from MLflow rather than duplicated
      into JSONB.

    Correlation on the model axis is by lineage — see :meth:`overlaps`.
    Cross-axis correlation (e.g. a geospatial model whose output
    covers California) travels through companion dimensions on the
    same ``WorkspaceObject``: attach ``SpatialInfo`` / ``TemporalInfo``
    describing the model's training or output space, and the existing
    ``SpatialInfo.overlaps`` / ``TemporalInfo.overlaps`` carry the
    correlation. No changes to :meth:`overlaps` are needed for that.
    """

    framework: Annotated[str, Hint] = Field(
        default="sklearn",
        description="Model framework: sklearn, pytorch, xgboost, tensorflow, custom",
    )
    runtime_image: Annotated[str | None, Hint] = Field(
        default=None,
        description="Custom serving container image (overrides built-in runtime)",
    )
    registered_model_name: Annotated[str | None, Hint] = Field(
        default=None,
        description="MLflow registered model name — lineage identifier "
        "that binds successive training runs of the same model",
    )
    experiment_id: Annotated[str | None, Hint] = Field(
        default=None,
        description="MLflow experiment ID",
    )
    run_id: Annotated[str | None, Hint] = Field(
        default=None,
        description="MLflow run ID — blob pointer to the trained artifact",
    )
    input_schema: dict[str, Any] | None = Field(
        default=None,
        description="JSON Schema for endpoint inputs (sourced from MLflow)",
    )
    output_schema: dict[str, Any] | None = Field(
        default=None,
        description="JSON Schema for endpoint outputs (sourced from MLflow)",
    )
    metrics: dict[str, float] | None = Field(
        default=None,
        description="Training metrics (sourced from MLflow)",
    )

    # No propagate() override: the model axis has no ColumnBound fields —
    # its hints (run_id, framework) are identifiers, not column bindings —
    # so the base propagate() correctly drops it. A transform of a model's
    # output is a table, not the trained artifact.

    def overlaps(self, other: DimensionInfo) -> bool:
        """Two model runs overlap when they share a registered model name.

        A ``ModelInfo`` describes a single training run. Successive
        runs of the same model — retrains, versions, hyperparameter
        sweeps — are catalogued as separate ``WorkspaceObject``\\ s
        with their own ``ModelInfo``. They correlate along this axis
        by MLflow-registry lineage: same ``registered_model_name``
        means the same model in evolution.

        Unregistered runs have no lineage anchor and return ``False``
        — unlike ``SpatialInfo``, we don't
        conservatively assume overlap on unknowns, because two
        unregistered training artifacts are more likely unrelated than
        related.
        """
        if not isinstance(other, ModelInfo):
            return False
        if not self.registered_model_name or not other.registered_model_name:
            return False
        return self.registered_model_name == other.registered_model_name

    @property
    def summary(self) -> str:
        parts = [f"model({self.framework}"]
        if self.registered_model_name:
            parts.append(f", {self.registered_model_name}")
        if self.metrics:
            top = sorted(self.metrics.items(), key=lambda kv: -kv[1])[:2]
            metrics_str = ", ".join(f"{k}={v:.3f}" for k, v in top)
            parts.append(f", {metrics_str}")
        return "".join(parts) + ")"

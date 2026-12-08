"""Roots MLOps - Machine Learning Operations MCP server.

Provides experiment tracking, model training, feature engineering,
model registry, and inference capabilities for geospatial ML workflows.
Backed by MLflow for experiment tracking and model registry,
with Kubernetes Jobs for distributed training.
"""

__all__ = [
    "MLOpsConfig",
]

from fangorn.roots.mlops.training.config import MLOpsConfig

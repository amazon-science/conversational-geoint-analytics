"""Per-server tool context for mlops.

Handlers receive a :class:`MlopsToolContext` via ``tool_scope``. It bundles
the authenticated worker context with typed clients (MLflow, Jobs, KServe)
so handlers see one typed object instead of reaching into ``app.state``.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field, SkipValidation

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.core import BaseStorage
from fangorn.roots.mlops.training.clients.job_client import JobClient
from fangorn.roots.mlops.training.clients.kserve_client import KServeClient
from fangorn.roots.mlops.training.clients.mlflow_client import MLflowClient
from fangorn.roots.mlops.training.services.model_loader import ModelLoader


class MlopsToolContext(BaseToolContext):
    """Typed context passed to every mlops tool handler."""

    mlflow: Annotated[MLflowClient, SkipValidation] = Field(repr=False)
    jobs: Annotated[JobClient, SkipValidation] = Field(repr=False)
    kserve: Annotated[KServeClient, SkipValidation] = Field(repr=False)
    s3_session: Annotated[Any, SkipValidation] = Field(repr=False)
    duckdb_pool: Annotated[AsyncDuckDBPool, SkipValidation] = Field(repr=False)
    storage: Annotated[BaseStorage, SkipValidation] = Field(repr=False)
    model_loader: Annotated[ModelLoader, SkipValidation] = Field(repr=False)
    env_from: list[dict] | None = Field(default=None, repr=False)
    service_account: str = Field(default="fangorn-platform", repr=False)

"""Workspace scoping for MLflow experiment and registered-model names.

Experiment names use ``/`` so MLflow renders a folder tree in its UI;
registered-model names use ``__`` because MLflow forbids ``/`` in
registered-model names. Both schemes prefix the workspace_id so
experiments and models from different workspaces don't collide in the
shared tracking server.

Training Jobs share one K8s namespace, so they are scoped by the
``fangorn.dev/workspace-id`` label stamped at submission instead.
"""

from __future__ import annotations

import re
from typing import Any

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import raise_tool_error

EXPERIMENT_SEP = "/"
MODEL_SEP = "__"
JOB_WORKSPACE_LABEL = "fangorn.dev/workspace-id"

# K8s Job names that also serve as the ``job-name`` pod label are RFC 1123
# labels: lowercase alphanumerics and hyphens, at most 63 characters.
_DNS1123_LABEL = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")


def experiment_prefix(workspace_id: str) -> str:
    return f"{workspace_id}{EXPERIMENT_SEP}"


def model_prefix(workspace_id: str) -> str:
    return f"{workspace_id}{MODEL_SEP}"


def scope_experiment(name: str, workspace_id: str) -> str:
    prefix = experiment_prefix(workspace_id)
    return name if name.startswith(prefix) else f"{prefix}{name}"


def scope_model(name: str, workspace_id: str) -> str:
    prefix = model_prefix(workspace_id)
    return name if name.startswith(prefix) else f"{prefix}{name}"


def strip_experiment_prefix(name: str, workspace_id: str) -> str:
    prefix = experiment_prefix(workspace_id)
    return name[len(prefix) :] if name.startswith(prefix) else name


def strip_model_prefix(name: str, workspace_id: str) -> str:
    prefix = model_prefix(workspace_id)
    return name[len(prefix) :] if name.startswith(prefix) else name


def require_experiment_prefix(name: str, workspace_id: str, resource_kind: str) -> None:
    """Raise WORKSPACE_ACCESS_DENIED unless ``name`` belongs to ``workspace_id``."""
    if not name.startswith(experiment_prefix(workspace_id)):
        raise_tool_error(
            f"{resource_kind} '{name}' does not belong to workspace {workspace_id}",
            ErrorCode.WORKSPACE_ACCESS_DENIED,
        )


def require_model_prefix(name: str, workspace_id: str, resource_kind: str) -> None:
    """Raise WORKSPACE_ACCESS_DENIED unless ``name`` belongs to ``workspace_id``."""
    if not name.startswith(model_prefix(workspace_id)):
        raise_tool_error(
            f"{resource_kind} '{name}' does not belong to workspace {workspace_id}",
            ErrorCode.WORKSPACE_ACCESS_DENIED,
        )


def require_valid_job_id(job_id: str) -> None:
    """Raise VALIDATION_ERROR unless ``job_id`` is a K8s RFC 1123 label.

    ``job_id`` is interpolated into K8s API paths and label selectors, so
    anything else is rejected before a URL is built.
    """
    if not _DNS1123_LABEL.fullmatch(job_id):
        raise_tool_error(
            f"Invalid training job ID {job_id!r}: expected lowercase "
            "alphanumerics and hyphens, at most 63 characters.",
            ErrorCode.VALIDATION_ERROR,
        )


def require_job_workspace(job: dict[str, Any], job_id: str, workspace_id: str) -> None:
    """Raise WORKSPACE_ACCESS_DENIED unless the Job is labelled ``workspace_id``.

    Fails closed: a Job with no workspace label, or a caller with no
    workspace, is denied.
    """
    labels = (job.get("metadata") or {}).get("labels") or {}
    if not workspace_id or labels.get(JOB_WORKSPACE_LABEL) != workspace_id:
        raise_tool_error(
            f"Job '{job_id}' does not belong to workspace {workspace_id}",
            ErrorCode.WORKSPACE_ACCESS_DENIED,
        )

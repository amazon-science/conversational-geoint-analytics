"""Shared handling for an MLflow lookup that raised."""

from __future__ import annotations

from fangorn.roots.core import classify_external_error, describe_external_error
from fangorn.roots.mlops.training.clients.mlflow_client import is_not_found
from fangorn.roots.mlops.training.context import MlopsToolContext


def raise_unless_not_found(
    tc: MlopsToolContext, error: Exception, subject: str
) -> None:
    """Fail with the right class when MLflow could not answer; pass on a real miss.

    Args:
        tc: The tool context whose ``raise_error`` reports the failure.
        error: The exception the lookup raised.
        subject: What was being looked up, for the message (``"run 'abc'"``).
    """
    if not is_not_found(error):
        tc.raise_error(
            f"MLflow lookup of {subject} failed: {describe_external_error(error)}",
            classify_external_error(error),
        )

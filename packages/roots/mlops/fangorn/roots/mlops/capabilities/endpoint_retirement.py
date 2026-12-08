"""Tear down an endpoint once no capability or candidate version uses it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.roots.mlops.capabilities.context import CapabilitiesToolContext


async def retire_endpoint(
    tc: CapabilitiesToolContext, workspace_id: str, endpoint_name: str
) -> str | None:
    """Delete an endpoint a capability left, unless another capability uses it.

    Call it after the capability's row has moved off the endpoint or been
    deleted. An endpoint a candidate version is on is kept too. Best-effort:
    that row change has already happened, so a failure here is reported rather
    than raised.

    Args:
        tc: Context of the tool that changed the row.
        workspace_id: Workspace whose capabilities might share the endpoint.
        endpoint_name: InferenceService to delete.

    Returns:
        Why the endpoint is still running, or None once it is gone.
    """
    tc.verifier.invalidate(endpoint_name)
    try:
        users = await tc.store.endpoint_users(workspace_id, endpoint_name)
        if users:
            return (
                f"The endpoint {endpoint_name!r} is still used by "
                f"{', '.join(users)}, so it was kept."
            )
        await tc.verifier.delete_inference_service(endpoint_name, workspace_id)
    except Exception as e:
        logger.warning(
            f"Endpoint {endpoint_name!r} was not torn down: {e}",
            endpoint=endpoint_name,
        )
        return (
            f"The endpoint {endpoint_name!r} could not be removed ({e}); it is "
            "still running and must be deleted."
        )
    return None


__all__ = ["retire_endpoint"]

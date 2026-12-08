"""Presigned reads for the dataset a capability is asked to score.

A model-backed compute endpoint reads its input dataset from object storage,
inside a pod that runs agent-authored code. That pod deliberately holds no read
permission on the workspace data prefix: its Pod Identity role grants
``s3:GetObject`` on predictor artifacts only, so capability code cannot reach
another workspace's data even by calling S3 directly.

The read is therefore granted per request rather than per role. This server
already validates the request-supplied location against the caller's workspace
(:func:`fangorn.roots.mlops.capabilities._dynamic.validate_dataset_refs`); it then presigns a
GET for exactly that object and passes the URL alongside the location. The
predictor fetches the URL with no credentials at all, which makes the workspace
boundary something the endpoint *cannot* widen instead of something it is
trusted not to.

URLs are minted per invocation and never persisted. A capability row stores only
the location, because a stored URL would either expire before it was used or
outlive the check that authorised it.
"""

from __future__ import annotations

import urllib.parse
from typing import Any

from fangorn.heartwood.aws import get_aws_session
from fangorn.heartwood.logging import logger
from fangorn.roots.core.storage import is_under_prefix

# Key added to a dataset handle to carry its presigned GET. Duplicated as
# ``DATASET_URL_KEY`` in ``roots/predictor/harness.py``: the predictor image
# copies only ``roots/predictor/``, so the harness cannot import this module.
# A unit test pins the two spellings together.
DATASET_URL_KEY = "url"

# Long enough for a cold predictor to finish pulling its image, load its model,
# and read the dataset; short enough that a URL leaked through a log or a
# response body is not a durable credential. The predict call itself is bounded
# by ``predict_timeout``, which is smaller than this.
DEFAULT_URL_TTL_SECONDS = 900


def is_dataset_ref(value: Any) -> bool:
    """Whether ``value`` is the ``WorkspaceObject`` shape the SDK hands out.

    Matches :func:`fangorn.roots.mlops.capabilities._dynamic.validate_dataset_refs` exactly:
    the set of arguments that gets presigned must be the set that got checked,
    or an argument could be signed without having been validated.
    """
    if not isinstance(value, dict):
        return False
    location = value.get("location")
    return isinstance(location, str) and location.startswith("s3://")


async def presign_dataset_refs(
    payload: dict[str, Any],
    *,
    allowed_prefix: str | None,
    s3_session: Any | None = None,
    expires_in: int = DEFAULT_URL_TTL_SECONDS,
) -> dict[str, Any]:
    """Return ``payload`` with a presigned GET added to each dataset handle.

    ``allowed_prefix`` is re-checked here rather than trusted from the caller.
    This is the step that mints a credential, so it is the wrong place to
    assume an earlier gate ran: a future caller that forgets to validate gets a
    refusal instead of a signed URL for an arbitrary object.

    Args:
        payload: The invocation kwargs. Values that are not dataset handles are
            passed through untouched.
        allowed_prefix: The workspace's data prefix (``s3://bucket/xylem/<ws>``).
            May be ``None`` when no handle is present; a handle with no prefix
            to check against is refused.
        s3_session: aiobotocore session; defaults to the process-wide one.
        expires_in: URL lifetime in seconds.

    Returns:
        A shallow copy of ``payload`` whose handles carry an extra
        :data:`DATASET_URL_KEY`. The original dict is not mutated — the caller
        persists the unsigned form.

    Raises:
        ValueError: If a handle sits outside ``allowed_prefix``, or a handle is
            present and ``allowed_prefix`` is unset.
    """
    refs = {key: value for key, value in payload.items() if is_dataset_ref(value)}
    if not refs:
        return payload

    prefix = (allowed_prefix or "").rstrip("/")
    if not prefix:
        raise ValueError(
            "refusing to presign a dataset read: no workspace data prefix was "
            "supplied, so there is nothing to check the location against."
        )

    session = s3_session or get_aws_session()
    signed = dict(payload)
    async with session.create_client("s3") as s3:
        for key, ref in refs.items():
            location = str(ref["location"])
            if not is_under_prefix(location, prefix):
                raise ValueError(
                    f"refusing to presign {location} for argument {key!r}: it "
                    f"is outside the workspace boundary {prefix}."
                )
            parsed = urllib.parse.urlparse(location)
            url = await s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": parsed.netloc,
                    "Key": parsed.path.lstrip("/"),
                },
                ExpiresIn=expires_in,
            )
            signed[key] = {**ref, DATASET_URL_KEY: url}

    # The URL is a credential; the location is not. Log only the location.
    logger.debug(
        f"Presigned {len(refs)} dataset read(s) for the predictor",
        arguments=sorted(refs),
        expires_in=expires_in,
    )
    return signed

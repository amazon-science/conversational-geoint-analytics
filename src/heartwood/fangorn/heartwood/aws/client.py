"""Async AWS client factory backed by aiobotocore.

Why a seam: the codebase previously constructed aioboto3 sessions in a dozen
modules. When aioboto3 went dormant, its exact ``aiobotocore==`` pin capped
botocore — and therefore boto3 — for the entire workspace (MR !529). Every
async AWS client is created here so the next SDK swap is a one-file change,
mirroring ``fangorn.heartwood.db`` (the IAM-auth seam).
"""

from __future__ import annotations

import os
from typing import Protocol

from aiobotocore.config import AioConfig
from aiobotocore.session import AioSession, ClientCreatorContext, get_session

# Environment variables through which botocore picks up a custom S3 endpoint
# (the chart sets AWS_ENDPOINT_URL_S3 from objectStorage.endpoint).
_S3_ENDPOINT_ENV = ("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL")

_session: AioSession | None = None


class AwsSessionMetadata(Protocol):
    """Offline session-metadata surface: partition and region lookups only.

    The subset of the session used for enumeration that needs no client or
    credential construction (those go through :func:`aws_client`). Callers that
    fan out across regions type against this rather than the concrete session so
    the lookups stay injectable in tests. ``AioSession.get_available_regions`` is
    a coroutine, unlike botocore's synchronous ``Session`` method of the same
    name.
    """

    async def get_available_regions(
        self,
        service_name: str,
        partition_name: str = "aws",
    ) -> list[str]: ...

    def get_partition_for_region(self, region_name: str) -> str: ...


def get_aws_session() -> AioSession:
    """Return the process-wide AWS session.

    Credential resolution and caching (env, profile, IMDS/pod identity) live
    on the session, so sharing one avoids re-resolving credentials per client.

    Every S3 client the session creates addresses buckets in the deployment's
    region (see :func:`_s3_regional_defaults`), so callers never configure it.
    """
    global _session
    if _session is None:
        _session = get_session()
        _s3_regional_defaults(_session)
    return _session


def _s3_regional_defaults(session: AioSession) -> None:
    """Make the session's S3 clients sign the bucket's regional host.

    botocore's default addressing signs presigned URLs for the global
    ``<bucket>.s3.amazonaws.com`` host. Outside us-east-1 that name only
    resolves to the bucket's region once S3's DNS has caught up — hours, for a
    new bucket — and until then it answers 307 to the regional host, which a
    browser PUT, an HTTP client or the KServe predictor cannot follow without
    breaking the upload or the signature. Virtual-hosted addressing signs
    ``<bucket>.s3.<region>.amazonaws.com``, the region being the client's: the
    deployment's (``AWS_DEFAULT_REGION``, which the chart sets on every pod)
    unless the caller names one.

    Set as the session's default client config, so it reaches every S3 client
    however it is created — :func:`aws_client` or ``session.create_client`` —
    and merges under any ``config`` a caller passes. The ``s3`` option is
    ignored by every other service.

    A custom endpoint (MinIO and other S3-compatible stores) is left to
    botocore's own addressing: those are reached by path, not by a bucket
    subdomain.

    Args:
        session: The session to configure.
    """
    if any(os.environ.get(name) for name in _S3_ENDPOINT_ENV):
        return
    session.set_default_client_config(AioConfig(s3={"addressing_style": "virtual"}))


def aws_client(service: str, **client_kwargs: object) -> ClientCreatorContext:
    """Create an async AWS client as an async context manager.

    Usage::

        async with aws_client("s3") as s3:
            response = await s3.get_object(Bucket=bucket, Key=key)

    Args:
        service: AWS service name (e.g. ``"s3"``, ``"bedrock-runtime"``).
        **client_kwargs: Forwarded to the client constructor
            (``region_name``, ``endpoint_url``, ``config``, ...).

    Returns:
        An async context manager yielding the client.
    """
    return get_aws_session().create_client(service, **client_kwargs)

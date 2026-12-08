"""AWS enumeration plumbing shared between the Bedrock provider adapters.

This is an implementation detail of the AWS-backed adapters, not part of the
provider port: the discovery-scope parameter object, region resolution and
bounded per-region fan-out, and capability classification over the
Bedrock/Mantle metadata shape. A non-AWS adapter (OpenAI SaaS, LiteLLM proxy)
imports none of it.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel

from fangorn.entmoot.domain.models.llm import (
    TOOL_CAPABILITY_UNSUPPORTED,
    TOOL_CAPABILITY_UNVERIFIED,
    DiscoveredModel,
    ModelAvailability,
    ModelCapabilities,
)
from fangorn.entmoot.infrastructure.llm.base import (
    ProviderDiscovery,
    feature_enabled,
    json_safe,
    safe_error,
)
from fangorn.heartwood.aws import AwsSessionMetadata, aws_client, get_aws_session
from fangorn.heartwood.logging import logger

_REGION_PAGE_SIZE = 50
TEXT_STREAMING_UNSUPPORTED = "Entmoot requires streaming text input and output"


class DiscoveryScope(BaseModel):
    """Region-discovery parameters for one provider-adapter build.

    Bundles the knobs a caller may override per build: the region scope, the
    home region, the per-provider region fan-out bound, and an explicit region
    override. Unset region/numeric fields fall back to ``EntmootConfig`` in
    ``create_provider_adapters``.
    """

    region_scope: Literal["all-regions", "single-region"] = "single-region"
    default_region: str | None = None
    max_parallel_regions: int | None = None
    regions: list[str] | None = None


class CatalogSourceUnavailable(RuntimeError):
    """Raised when a provider does not offer a catalog in a region."""


class BotoSession(AwsSessionMetadata, Protocol):
    """The ``fangorn.heartwood.aws`` session-metadata surface, as used by these adapters.

    Extends heartwood's seam type unchanged: client and credential construction
    still go through ``aws_client`` / ``get_aws_session`` so cross-region
    discovery never races concurrent boto3 client construction on a shared
    session.
    """


async def resolve_regions(
    *,
    region_scope: str,
    default_region: str,
    partition: str,
    override: list[str] | None = None,
) -> list[str]:
    """Resolve the region universe for cross-region discovery.

    Single-region deployments discover only their home region. Otherwise the
    Bedrock partition regions are intersected with the account's opted-in
    regions (via the Account API), falling back to the raw partition list when
    that API is unavailable. The partition region list is offline session
    metadata; the Account lookup goes through the async seam.
    """
    if region_scope == "single-region":
        return [default_region]
    if override is not None:
        return sorted(set(override))
    # AioSession.get_available_regions is a coroutine, unlike botocore's sync
    # Session method of the same name — it must be awaited.
    regions = set(
        await get_aws_session().get_available_regions(
            "bedrock", partition_name=partition
        )
    )
    regions.add(default_region)
    try:
        enabled_regions: set[str] = set()
        token: str | None = None
        async with aws_client("account", region_name=default_region) as account:
            while True:
                request: dict[str, Any] = {
                    "RegionOptStatusContains": ["ENABLED", "ENABLED_BY_DEFAULT"],
                    "MaxResults": _REGION_PAGE_SIZE,
                }
                if token:
                    request["NextToken"] = token
                response = await account.list_regions(**request)
                enabled_regions.update(
                    str(region["RegionName"])
                    for region in response.get("Regions", [])
                    if region.get("RegionName")
                )
                token = response.get("NextToken")
                if not token:
                    break
    except (BotoCoreError, ClientError) as error:
        logger.info(
            "AWS Account region discovery unavailable; using partition regions",
            partition=partition,
            error=safe_error(error),
        )
        return sorted(regions)
    enabled_regions.add(default_region)
    return sorted(regions & enabled_regions)


async def discover_across_regions(
    regions: list[str],
    worker: Callable[[str], Awaitable[list[DiscoveredModel]]],
    *,
    max_parallel: int,
) -> ProviderDiscovery:
    """Run ``worker(region)`` across regions under a concurrency bound.

    ``CatalogSourceUnavailable`` (the provider has no catalog in a region) is
    skipped silently; any other exception is recorded under the region key.
    """
    semaphore = asyncio.Semaphore(max_parallel)

    async def bounded(region: str) -> list[DiscoveredModel]:
        async with semaphore:
            return await worker(region)

    tasks = [(region, asyncio.create_task(bounded(region))) for region in regions]
    models: list[DiscoveredModel] = []
    errors: dict[str, str] = {}
    for region, task in tasks:
        try:
            models.extend(await task)
        except CatalogSourceUnavailable:
            continue
        except Exception as error:  # noqa: BLE001  (per-region isolation)
            errors[region] = safe_error(error)
    return ProviderDiscovery(models=models, errors=errors)


def is_name_resolution_error(error: BaseException) -> bool:
    """Whether an exception chain contains a DNS resolution failure."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, socket.gaierror):
            return True
        pending.extend(
            linked
            for linked in (current.__cause__, current.__context__)
            if linked is not None
        )
    return False


def classify_capabilities(
    model_id: str,
    *,
    has_text_input: bool,
    has_text_output: bool,
    streaming: bool,
    metadata: dict[str, Any],
) -> tuple[ModelCapabilities, bool, bool]:
    """Derive capabilities and whether tool support is known from metadata."""
    del model_id
    features = metadata.get("capabilities") or metadata.get("features") or []
    tool_use = feature_enabled(features, "tool")
    tool_capability_known = feature_declared(features, "tool")
    base_compatible = has_text_input and has_text_output and streaming
    compatible = base_compatible and tool_use
    return (
        ModelCapabilities(
            chat=compatible,
            seads=compatible,
            streaming=streaming,
            tool_use=tool_use,
        ),
        base_compatible,
        tool_capability_known,
    )


def classify_compatibility(
    availability: ModelAvailability,
    reasons: list[str],
    *,
    capabilities: ModelCapabilities,
    base_compatible: bool,
    tool_capability_known: bool,
) -> tuple[ModelAvailability, bool]:
    """Resolve final availability + selectability from provider-declared metadata."""
    if availability != ModelAvailability.AVAILABLE:
        return availability, False
    if not base_compatible:
        reasons.append(TEXT_STREAMING_UNSUPPORTED)
        return ModelAvailability.UNSUPPORTED, False
    if capabilities.tool_use:
        return availability, True
    if tool_capability_known:
        reasons.append(TOOL_CAPABILITY_UNSUPPORTED)
        return ModelAvailability.UNSUPPORTED, False
    reasons.append(TOOL_CAPABILITY_UNVERIFIED)
    return availability, False


def feature_declared(features: Any, needle: str) -> bool:
    """Whether a feature key is present at all (regardless of truthiness)."""
    if isinstance(features, dict):
        return any(needle in str(key).lower() for key in features)
    return feature_enabled(features, needle)


__all__ = [
    "BotoSession",
    "CatalogSourceUnavailable",
    "DiscoveryScope",
    "TEXT_STREAMING_UNSUPPORTED",
    "classify_capabilities",
    "classify_compatibility",
    "discover_across_regions",
    "feature_declared",
    "feature_enabled",
    "is_name_resolution_error",
    "json_safe",
    "resolve_regions",
]

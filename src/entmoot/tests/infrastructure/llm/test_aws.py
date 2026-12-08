"""AWS enumeration plumbing: region resolution and bounded fan-out."""

import inspect
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError, UnknownServiceError

from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCapabilities,
    ModelRef,
)
from fangorn.entmoot.infrastructure.llm import aws as aws_module
from fangorn.entmoot.infrastructure.llm.aws import (
    CatalogSourceUnavailable,
    discover_across_regions,
    resolve_regions,
)
from fangorn.heartwood.aws import get_aws_session


class _MetadataSession:
    """Offline session metadata surface used by ``resolve_regions``."""

    def __init__(self, available_regions: list[str]) -> None:
        self.available_regions = available_regions
        self.available_region_requests: list[tuple[str, str]] = []

    async def get_available_regions(
        self, service: str, partition_name: str = "aws"
    ) -> list[str]:
        # Async, mirroring aiobotocore's AioSession (botocore's is sync) — the
        # method resolve_regions must await.
        self.available_region_requests.append((service, partition_name))
        return self.available_regions


class _AccountClient:
    """Fake async ``account`` client entered via ``aws_client(...)``."""

    def __init__(
        self,
        *,
        responses: list[dict[str, object]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.responses = responses or []
        self.error = error
        self.requests: list[dict[str, object]] = []

    async def __aenter__(self) -> "_AccountClient":
        # ``aws_client`` raises for an unsupported service at enter time.
        if isinstance(self.error, UnknownServiceError):
            raise self.error
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def list_regions(self, **kwargs: object) -> dict[str, object]:
        if self.error is not None:
            raise self.error
        self.requests.append(kwargs)
        return self.responses[len(self.requests) - 1]


def _patched(session: _MetadataSession, account: _AccountClient):
    """Patch the aws seam so ``resolve_regions`` uses the fakes."""
    return patch.multiple(
        aws_module,
        get_aws_session=MagicMock(return_value=session),
        aws_client=MagicMock(return_value=account),
    )


def test_real_session_exposes_an_awaitable_region_lookup() -> None:
    # resolve_regions awaits this; botocore's Session method is sync, so an
    # aiobotocore change back to a sync signature would silently empty the
    # catalog rather than fail. Constructing the session resolves no
    # credentials and makes no network call.
    assert inspect.iscoroutinefunction(get_aws_session().get_available_regions)


@pytest.mark.asyncio
async def test_single_region_scope_only_returns_the_configured_region() -> None:
    regions = await resolve_regions(
        region_scope="single-region",
        default_region="us-east-1",
        partition="aws",
        override=["eu-west-1", "us-west-2"],
    )
    assert regions == ["us-east-1"]


@pytest.mark.asyncio
async def test_all_region_scope_intersects_sdk_and_account_enabled_regions() -> None:
    session = _MetadataSession(["af-south-1", "eu-west-1", "us-east-1"])
    account = _AccountClient(
        responses=[
            {
                "Regions": [
                    {"RegionName": "us-east-1", "RegionOptStatus": "ENABLED"},
                    {"RegionName": "moon-1", "RegionOptStatus": "ENABLED"},
                ],
                "NextToken": "next-page",
            },
            {"Regions": [{"RegionName": "eu-west-1", "RegionOptStatus": "ENABLED"}]},
        ]
    )

    with _patched(session, account):
        regions = await resolve_regions(
            region_scope="all-regions",
            default_region="us-east-1",
            partition="aws",
        )

    assert regions == ["eu-west-1", "us-east-1"]
    assert session.available_region_requests == [("bedrock", "aws")]
    assert account.requests == [
        {
            "RegionOptStatusContains": ["ENABLED", "ENABLED_BY_DEFAULT"],
            "MaxResults": 50,
        },
        {
            "RegionOptStatusContains": ["ENABLED", "ENABLED_BY_DEFAULT"],
            "MaxResults": 50,
            "NextToken": "next-page",
        },
    ]


@pytest.mark.asyncio
async def test_govcloud_resolution_uses_the_deployment_partition() -> None:
    session = _MetadataSession(["us-gov-east-1", "us-gov-west-1"])
    account = _AccountClient(
        responses=[
            {
                "Regions": [
                    {
                        "RegionName": "us-gov-west-1",
                        "RegionOptStatus": "ENABLED_BY_DEFAULT",
                    }
                ]
            }
        ]
    )

    with _patched(session, account):
        regions = await resolve_regions(
            region_scope="all-regions",
            default_region="us-gov-west-1",
            partition="aws-us-gov",
        )

    assert regions == ["us-gov-west-1"]
    assert session.available_region_requests == [("bedrock", "aws-us-gov")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "region_error",
    [
        ClientError(
            {
                "Error": {"Code": "AccessDeniedException"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
            "ListRegions",
        ),
        UnknownServiceError(service_name="account", known_service_names=[]),
    ],
    ids=["access-denied", "unsupported"],
)
async def test_resolution_falls_back_when_account_catalog_is_unavailable(
    region_error: Exception,
) -> None:
    session = _MetadataSession(["eu-west-1", "us-east-1"])
    account = _AccountClient(error=region_error)

    with _patched(session, account):
        regions = await resolve_regions(
            region_scope="all-regions",
            default_region="us-east-1",
            partition="aws",
        )

    assert regions == ["eu-west-1", "us-east-1"]


def _model(region: str) -> DiscoveredModel:
    return DiscoveredModel(
        ref=ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id="model",
            region=region,
        ),
        display_name="model",
        provider_name="test",
        source_type="foundation_model",
        capabilities=ModelCapabilities(streaming=True, tool_use=True),
        availability=ModelAvailability.AVAILABLE,
        selectable=True,
        discovered_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_discover_across_regions_collects_all_models() -> None:
    async def worker(region: str) -> list[DiscoveredModel]:
        return [_model(region)]

    result = await discover_across_regions(
        ["us-east-1", "eu-west-1"], worker, max_parallel=2
    )

    assert sorted(m.ref.region for m in result.models) == ["eu-west-1", "us-east-1"]
    assert result.errors == {}


@pytest.mark.asyncio
async def test_discover_across_regions_skips_unavailable_and_records_errors() -> None:
    async def worker(region: str) -> list[DiscoveredModel]:
        if region == "skip-me":
            raise CatalogSourceUnavailable("no catalog here")
        if region == "boom":
            raise ValueError("catalog blew up")
        return [_model(region)]

    result = await discover_across_regions(
        ["us-east-1", "skip-me", "boom"], worker, max_parallel=3
    )

    assert [m.ref.region for m in result.models] == ["us-east-1"]
    assert result.errors == {"boom": "ValueError: catalog blew up"}

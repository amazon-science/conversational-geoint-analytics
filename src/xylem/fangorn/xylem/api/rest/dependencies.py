"""Shared dependencies for FastAPI routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from fangorn.heartwood import RequestContext
from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.warden.client import WardenClient, get_request_context
from fangorn.xylem.domain.interfaces import WorkspaceMetadataStore
from fangorn.xylem.domain.services import (
    DownloadUrlService,
    GatewayService,
    ObjectCatalogueService,
    UploadService,
)
from fangorn.xylem.domain.services.lineage import LineageService


def get_datastore(request: Request) -> ObjectCatalogueService:
    """Get the shared ObjectCatalogueService instance from app state.

    Fail-closed: raises 503 if it is not available (e.g. before startup).
    """
    datastore = getattr(request.app.state, "datastore", None)
    if datastore is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Datastore not initialized",
        )
    return datastore


def get_download_service(request: Request) -> DownloadUrlService:
    """Get the shared DownloadUrlService instance from app state.

    Fail-closed: raises 503 if the service is not available. Minting a URL with
    an ad-hoc default TTL would silently ignore the configured lifetime, so a
    missing service is an error rather than something to work around.
    """
    downloads = getattr(request.app.state, "download_service", None)
    if downloads is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Download service not initialized",
        )
    return downloads


def get_upload_service(request: Request) -> UploadService:
    """Get the shared UploadService instance from app state.

    Fail-closed for the same reason as ``get_download_service``: the alternative
    is handing out a write credential from an ad-hoc service the app never
    configured, which is worse than refusing the upload.
    """
    uploads = getattr(request.app.state, "upload_service", None)
    if uploads is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Upload service not initialized",
        )
    return uploads


def get_duckdb_pool(request: Request) -> AsyncDuckDBPool:
    """Get the shared DuckDB pool instance from app state.

    Fail-closed: raises 503 if it is not available (e.g. before startup).
    """
    duckdb_pool = getattr(request.app.state, "duckdb_pool", None)
    if duckdb_pool is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="DuckDB pool not initialized",
        )
    return duckdb_pool


def get_metadata_store(request: Request) -> WorkspaceMetadataStore:
    """Get the shared metadata store instance from app state.

    Fail-closed: raises 503 if it is not available (e.g. before startup).
    """
    metadata_store = getattr(request.app.state, "metadata_store", None)
    if metadata_store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Metadata store not initialized",
        )
    return metadata_store


def get_gateway_service(request: Request) -> GatewayService:
    """Get the shared GatewayService instance from app state.

    Fail-closed: raises 503 if gateway service is not available.
    """
    gateway = getattr(request.app.state, "gateway_service", None)
    if gateway is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Gateway service not initialized",
        )
    return gateway


def get_lineage_service(request: Request) -> LineageService:
    """Get the shared LineageService instance from app state.

    Fail-closed: raises 503 if lineage service is not available.
    """
    svc = getattr(request.app.state, "lineage_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Lineage service not initialized",
        )
    return svc


def get_warden_client(request: Request) -> WardenClient:
    """Get the WardenClient from app state for resource permission checks.

    Fail-closed: raises 503 if warden client is not available.
    """
    warden = getattr(request.app.state, "warden", None)
    if warden is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
        )
    return warden


# Type aliases for dependency injection
DatastoreDep = Annotated[ObjectCatalogueService, Depends(get_datastore)]
DownloadServiceDep = Annotated[DownloadUrlService, Depends(get_download_service)]
UploadServiceDep = Annotated[UploadService, Depends(get_upload_service)]
DuckDBPoolDep = Annotated[AsyncDuckDBPool, Depends(get_duckdb_pool)]
MetadataStoreDep = Annotated[WorkspaceMetadataStore, Depends(get_metadata_store)]
GatewayServiceDep = Annotated[GatewayService, Depends(get_gateway_service)]
RequestContextDep = Annotated[RequestContext, Depends(get_request_context)]
WardenClientDep = Annotated[WardenClient, Depends(get_warden_client)]
LineageServiceDep = Annotated[LineageService, Depends(get_lineage_service)]

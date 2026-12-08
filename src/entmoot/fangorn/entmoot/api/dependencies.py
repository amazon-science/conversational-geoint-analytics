"""FastAPI dependency injection helpers.

Provides typed access to shared resources from app state.
"""

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status

from fangorn.entmoot.application.context_blocks import ContextBlockService
from fangorn.entmoot.application.llm_settings import LLMSettingsService
from fangorn.entmoot.application.skills import SkillService
from fangorn.entmoot.application.system_prompt import SystemPromptService
from fangorn.entmoot.application.tool_controls import ToolControlService
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.interfaces.alert_store import AlertStore
from fangorn.entmoot.domain.interfaces.llm_settings_store import ILLMSettingsStore
from fangorn.entmoot.domain.interfaces.model_catalog import IModelCatalogService
from fangorn.entmoot.domain.interfaces.model_registry import IModelRegistry
from fangorn.entmoot.domain.interfaces.script_store import ScriptStore
from fangorn.entmoot.domain.interfaces.tool_settings_store import IToolSettingsStore
from fangorn.entmoot.infrastructure.clients import ValkeyClient, XylemClient
from fangorn.entmoot.infrastructure.llm.registry import ModelRegistry
from fangorn.heartwood import RequestContext
from fangorn.warden.client import WardenClient, get_request_context


@dataclass
class AppDependencies:
    """Bundle of dependencies from app state.

    Provides typed access to shared resources configured at startup.
    """

    config: EntmootConfig
    agent_store: Any | None  # AgentStore protocol
    xylem_client: XylemClient
    warden_client: WardenClient
    valkey_client: ValkeyClient | None = None
    session_store: Any | None = None  # ISessionStore protocol
    llm_settings_store: ILLMSettingsStore | None = None
    model_catalog: IModelCatalogService | None = None
    model_registry: IModelRegistry | None = None
    system_prompt_service: SystemPromptService | None = None


def get_dependencies(request: Request) -> AppDependencies:
    """Extract dependencies from FastAPI app state."""
    state = request.app.state

    config = getattr(state, "config", None) or EntmootConfig()

    xylem = getattr(state, "xylem_client", None)
    if xylem is None:
        raise RuntimeError("Xylem client not configured")

    warden = getattr(state, "warden_client", None)
    if warden is None:
        raise RuntimeError("Warden client not configured")

    return AppDependencies(
        config=config,
        agent_store=getattr(state, "agent_store", None),
        xylem_client=xylem,
        warden_client=warden,
        valkey_client=getattr(state, "valkey_client", None),
        session_store=getattr(state, "session_store", None),
        llm_settings_store=getattr(state, "llm_settings_store", None),
        model_catalog=getattr(state, "model_catalog_service", None),
        model_registry=getattr(state, "model_registry", None),
        system_prompt_service=getattr(state, "system_prompt_service", None),
    )


def get_script_store(request: Request) -> ScriptStore:
    """Get the script store from app state.

    Fail-closed: raises 503 if the store is not available.
    """
    store = getattr(request.app.state, "script_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Script store not initialized",
        )
    return store


def get_alert_store(request: Request) -> AlertStore:
    """Get the alert store from app state.

    Fail-closed: raises 503 if the store is not available.
    """
    store = getattr(request.app.state, "alert_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Alert store not initialized",
        )
    return store


def get_warden_client(request: Request) -> WardenClient:
    """Get the WardenClient from app state for resource permission checks.

    Fail-closed: raises 503 if the client is not available.
    """
    warden = getattr(request.app.state, "warden_client", None)
    if warden is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
        )
    return warden


def get_llm_settings_store(request: Request) -> ILLMSettingsStore:
    """Get the platform LLM settings store from app state.

    Fail-closed: raises 503 if the store is not available.
    """
    store = getattr(request.app.state, "llm_settings_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM settings store not initialized",
        )
    return store


def get_model_catalog_service(request: Request) -> IModelCatalogService:
    """Get the model catalog service from app state.

    Fail-closed: raises 503 if the service is not available.
    """
    service = getattr(request.app.state, "model_catalog_service", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Model catalog service not initialized",
        )
    return service


def get_model_registry(request: Request) -> ModelRegistry:
    """Get the model registry from app state.

    Fail-closed: raises 503 if the registry is not available.
    """
    registry = getattr(request.app.state, "model_registry", None)
    if registry is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Model registry not initialized",
        )
    return registry


def get_llm_settings_service(
    settings_store: Annotated[ILLMSettingsStore, Depends(get_llm_settings_store)],
    catalog_service: Annotated[
        IModelCatalogService, Depends(get_model_catalog_service)
    ],
) -> LLMSettingsService:
    """Compose the LLM settings use cases over the app-state store and catalog.

    Stateless, so it is built per request rather than held on app state; the
    503 for a missing store or catalog comes from the underlying providers.
    """
    return LLMSettingsService(settings_store, catalog_service)


def get_tool_control_service(request: Request) -> ToolControlService:
    """Compose the tool-control use cases over the app-state store.

    Stateless, so it is built per request. Fail-closed: 503 if the store is
    missing.
    """
    store: IToolSettingsStore | None = getattr(
        request.app.state, "tool_settings_store", None
    )
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tool settings not initialized",
        )
    return ToolControlService(store)


def _app_service(request: Request, name: str) -> Any:
    """Fail-closed: raises 503 if the app-state service is not available."""
    service = getattr(request.app.state, name, None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{name} not initialized",
        )
    return service


def get_skill_service(request: Request) -> SkillService:
    """Get the platform skill service from app state."""
    return _app_service(request, "skill_service")


def get_context_block_service(request: Request) -> ContextBlockService:
    """Get the platform context block service from app state."""
    return _app_service(request, "context_block_service")


def get_system_prompt_service(request: Request) -> SystemPromptService:
    """Get the base prompt service from app state."""
    return _app_service(request, "system_prompt_service")


ScriptStoreDep = Annotated[ScriptStore, Depends(get_script_store)]
SkillServiceDep = Annotated[SkillService, Depends(get_skill_service)]
ContextBlockServiceDep = Annotated[
    ContextBlockService, Depends(get_context_block_service)
]
SystemPromptServiceDep = Annotated[
    SystemPromptService, Depends(get_system_prompt_service)
]
AlertStoreDep = Annotated[AlertStore, Depends(get_alert_store)]
RequestContextDep = Annotated[RequestContext, Depends(get_request_context)]
WardenClientDep = Annotated[WardenClient, Depends(get_warden_client)]
LLMSettingsStoreDep = Annotated[ILLMSettingsStore, Depends(get_llm_settings_store)]
LLMSettingsServiceDep = Annotated[LLMSettingsService, Depends(get_llm_settings_service)]
ToolControlServiceDep = Annotated[ToolControlService, Depends(get_tool_control_service)]
ModelCatalogServiceDep = Annotated[
    IModelCatalogService, Depends(get_model_catalog_service)
]
ModelRegistryDep = Annotated[ModelRegistry, Depends(get_model_registry)]


__all__ = [
    "AlertStoreDep",
    "AppDependencies",
    "ContextBlockServiceDep",
    "SkillServiceDep",
    "SystemPromptServiceDep",
    "LLMSettingsServiceDep",
    "LLMSettingsStoreDep",
    "ToolControlServiceDep",
    "ModelCatalogServiceDep",
    "ModelRegistryDep",
    "RequestContextDep",
    "ScriptStoreDep",
    "WardenClientDep",
    "get_alert_store",
    "get_dependencies",
    "get_llm_settings_service",
    "get_llm_settings_store",
    "get_tool_control_service",
    "get_model_catalog_service",
    "get_model_registry",
    "get_script_store",
    "get_warden_client",
]

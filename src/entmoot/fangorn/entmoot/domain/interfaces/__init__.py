"""Domain interfaces - protocols for infrastructure.

Defines protocols that infrastructure layer must implement:
- IAgentStore: Agent persistence operations
- IToolGateway: Tool discovery and invocation
- ILLMModelFactory: Strands model construction
"""

from fangorn.entmoot.domain.interfaces.agent_store import IAgentStore
from fangorn.entmoot.domain.interfaces.alert_store import AlertStore
from fangorn.entmoot.domain.interfaces.code_executor import (
    ICodeExecutionResult,
    ICodeExecutor,
)
from fangorn.entmoot.domain.interfaces.kv_store import IKeyValueStore
from fangorn.entmoot.domain.interfaces.llm_model_factory import ILLMModelFactory
from fangorn.entmoot.domain.interfaces.llm_settings_store import (
    ILLMSettingsStore,
    RevisionConflictError,
)
from fangorn.entmoot.domain.interfaces.local_tools import ILocalToolHandler
from fangorn.entmoot.domain.interfaces.map_snapshot_inbox import IMapSnapshotInbox
from fangorn.entmoot.domain.interfaces.model_catalog import IModelCatalogService
from fangorn.entmoot.domain.interfaces.model_registry import (
    IModelRegistry,
    ModelNotDiscoveredError,
    ModelNotSelectableError,
)
from fangorn.entmoot.domain.interfaces.offload_storage import IOffloadStorage
from fangorn.entmoot.domain.interfaces.sandbox_factory import ISandboxFactory
from fangorn.entmoot.domain.interfaces.script_store import ScriptStore
from fangorn.entmoot.domain.interfaces.tool_gateway import IToolGateway

__all__ = [
    "IAgentStore",
    "IToolGateway",
    "ILLMModelFactory",
    "ILLMSettingsStore",
    "RevisionConflictError",
    "IModelCatalogService",
    "IModelRegistry",
    "ModelNotDiscoveredError",
    "ModelNotSelectableError",
    "IKeyValueStore",
    "IOffloadStorage",
    "ISandboxFactory",
    "ICodeExecutor",
    "ICodeExecutionResult",
    # Scripts (plans-as-code) and the monitors their runs declare
    "ScriptStore",
    "AlertStore",
    # Tools served in-process instead of through the gateway
    "ILocalToolHandler",
    # Browser replies to ui.snapshot()
    "IMapSnapshotInbox",
]

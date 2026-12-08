"""Domain models - entities and value objects.

This module contains the core domain models for Entmoot:
- Agent definitions and tool groups
- Tool specifications
- The discovered LLM model catalog
"""

from fangorn.entmoot.domain.models.agent import (
    AgentCreateRequest,
    AgentDefinition,
    AgentUpdateRequest,
    ExecutionMode,
    ExecutionRecord,
    ExecutionStatus,
    ToolGroup,
)
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    IModelRoutingSession,
    LLMProvider,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelRef,
    ModelSelector,
    ModelTestRequest,
    ModelTestResult,
)
from fangorn.entmoot.domain.models.tool_spec import (
    ToolSpecification,
)
from fangorn.heartwood.models import Message

__all__ = [
    "AgentDefinition",
    "AgentCreateRequest",
    "AgentUpdateRequest",
    "ExecutionMode",
    "ExecutionRecord",
    "ExecutionStatus",
    "ToolGroup",
    "Message",
    "ToolSpecification",
    "DiscoveredModel",
    "IModelRoutingSession",
    "LLMProvider",
    "LLMSettings",
    "LLMSettingsHistoryEntry",
    "LLMSettingsUpdateRequest",
    "ModelAvailability",
    "ModelCapabilities",
    "ModelCatalog",
    "ModelRef",
    "ModelSelector",
    "ModelTestRequest",
    "ModelTestResult",
]

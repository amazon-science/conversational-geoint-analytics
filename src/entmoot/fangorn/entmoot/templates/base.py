"""Base agent template for Entmoot.

Provides an abstract base class for defining agent templates that can be
instantiated into AgentDefinition objects.
"""

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from fangorn.entmoot.domain.models.agent import (
    AgentDefinition,
    ExecutionMode,
    ToolGroup,
)


class TemplateConfig(BaseModel):
    """Configuration options for template instantiation.

    Attributes:
        agent_id: Unique identifier for the created agent
        name_override: Override the template's default name
        description_override: Override the template's default description
        system_prompt_override: Override the template's system prompt
        additional_tool_groups: Extra tool groups to add
        model_id: Override the LLM model
        execution_mode: Override the execution mode
        max_iterations: Override max iterations
        created_by: User creating the agent
        metadata: Additional metadata to merge
    """

    agent_id: str = Field(description="Unique identifier for the agent")
    name_override: str | None = Field(default=None, description="Override name")
    description_override: str | None = Field(
        default=None, description="Override description"
    )
    system_prompt_override: str | None = Field(
        default=None, description="Override system prompt"
    )
    additional_tool_groups: list[ToolGroup] = Field(
        default_factory=list, description="Additional tool groups"
    )
    model_id: str | None = Field(default=None, description="Override model")
    execution_mode: ExecutionMode | None = Field(
        default=None, description="Override execution mode"
    )
    max_iterations: int | None = Field(
        default=None, ge=1, le=50, description="Override max iterations"
    )
    created_by: str | None = Field(default=None, description="Creator user ID")
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Additional metadata"
    )


class BaseAgentTemplate(ABC):
    """Abstract base class for agent templates.

    Templates define reusable agent configurations that can be instantiated
    into AgentDefinition objects. Each template provides:
    - A unique template name for registration
    - Default system prompt
    - Default tool groups
    - Default configuration parameters

    Subclasses must implement the abstract properties and can override
    the instantiate method for custom behavior.
    """

    @property
    @abstractmethod
    def template_name(self) -> str:
        """Unique name for this template.

        Used for registration and lookup in the TemplateRegistry.
        """
        ...

    @property
    @abstractmethod
    def default_name(self) -> str:
        """Default human-readable name for agents created from this template."""
        ...

    @property
    @abstractmethod
    def default_description(self) -> str:
        """Default description for agents created from this template."""
        ...

    @property
    @abstractmethod
    def default_system_prompt(self) -> str:
        """Default system prompt for agents created from this template."""
        ...

    @property
    @abstractmethod
    def default_tool_groups(self) -> list[ToolGroup]:
        """Default tool groups for agents created from this template."""
        ...

    @property
    def default_model_id(self) -> str | None:
        """Default LLM model ID. Override in subclasses."""
        return None

    @property
    def default_execution_mode(self) -> ExecutionMode:
        """Default execution mode. Override in subclasses."""
        return ExecutionMode.CHAT

    @property
    def default_max_iterations(self) -> int:
        """Default max iterations. Override in subclasses."""
        return 10

    @property
    def default_metadata(self) -> dict[str, Any]:
        """Default metadata. Override in subclasses."""
        return {"template": self.template_name}

    def instantiate(self, config: TemplateConfig) -> AgentDefinition:
        """Create an AgentDefinition from this template.

        Args:
            config: Configuration options for instantiation

        Returns:
            A new AgentDefinition based on this template
        """
        tool_groups_by_name: dict[str, ToolGroup] = {
            tg.name: tg for tg in self.default_tool_groups
        }
        for additional in config.additional_tool_groups:
            if additional.name in tool_groups_by_name:
                existing = tool_groups_by_name[additional.name]
                merged_tools = list(dict.fromkeys(existing.tools + additional.tools))
                tool_groups_by_name[additional.name] = ToolGroup(
                    name=existing.name,
                    description=additional.description or existing.description,
                    tools=merged_tools,
                )
            else:
                tool_groups_by_name[additional.name] = additional
        tool_groups = list(tool_groups_by_name.values())

        metadata = {**self.default_metadata, **config.metadata}

        return AgentDefinition(
            id=config.agent_id,
            name=config.name_override or self.default_name,
            description=config.description_override or self.default_description,
            system_prompt=config.system_prompt_override or self.default_system_prompt,
            tool_groups=tool_groups,
            execution_mode=config.execution_mode or self.default_execution_mode,
            model_id=config.model_id or self.default_model_id,
            max_iterations=config.max_iterations or self.default_max_iterations,
            created_by=config.created_by,
            metadata=metadata,
        )

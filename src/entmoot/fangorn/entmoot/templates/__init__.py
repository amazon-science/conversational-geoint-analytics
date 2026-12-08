"""Agent templates for Entmoot.

Templates turn a reusable configuration into an ``AgentDefinition``. This module
provides the primitives — the abstract ``BaseAgentTemplate`` and its
``TemplateConfig`` — as the substrate for the platform's "agent primitives are
CRUD operations" model (an agent/skill/template is a CRUD-managed entity).

The only seeded built-in agent is **Treebeard** (platform guide / discovery
assistant); the former geospatial seed agent was retired in favor of the chat
executor. New templates subclass ``BaseAgentTemplate`` and are managed via the
agent CRUD API.
"""

from fangorn.entmoot.templates.base import BaseAgentTemplate, TemplateConfig
from fangorn.entmoot.templates.seeder import (
    get_system_templates,
    seed_system_templates,
)
from fangorn.entmoot.templates.treebeard import get_treebeard_template

__all__ = [
    "BaseAgentTemplate",
    "TemplateConfig",
    "get_system_templates",
    "get_treebeard_template",
    "seed_system_templates",
]

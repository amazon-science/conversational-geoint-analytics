"""Entmoot - Agent Orchestration Service for the Fangorn Platform.

Entmoot provides stateless agent execution for the Fangorn platform.
It receives invocation requests with full context, executes agent logic
using LLMs and MCP tools, and returns results.

Key features:
- Stateless invocations (conversation state managed by caller)
- MCP tool integration via Xylem gateway
- Sandboxed Python execution via the CEDAR SDK
- Text summarization for long results

Package Structure (DDD Layout):
- domain/: Pure business logic (models, services, interfaces)
- application/: Use cases and orchestration
- infrastructure/: External concerns (clients, persistence, sandbox, observability)
- api/: FastAPI routes and middleware
- templates/: Agent templates

Import models from their canonical locations:
- fangorn.entmoot.domain.models.agent: AgentDefinition, ExecutionRecord
- heartwood.core.models: Message (shared across packages)
"""

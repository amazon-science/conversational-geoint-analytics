"""Shared executor factory for all execution modes.

Centralises executor construction so the config-to-parameter wiring is
defined once, for every composition root.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.entmoot.application.executors.chat import ChatExecutor
from fangorn.entmoot.application.executors.script.executor import ScriptExecutor
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.interfaces import IToolGateway
from fangorn.entmoot.domain.models.agent import ExecutionMode
from fangorn.entmoot.infrastructure.llm import LLMModelFactory
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import (
        ILLMModelFactory,
        ILocalToolHandler,
        IOffloadStorage,
    )
    from fangorn.entmoot.domain.interfaces.agent_context_provider import (
        IAgentContextProvider,
    )
    from fangorn.entmoot.domain.interfaces.map_snapshot_inbox import IMapSnapshotInbox
    from fangorn.entmoot.domain.interfaces.session_store import ISessionStore
    from fangorn.entmoot.domain.interfaces.tool_policy import IToolPolicy
    from fangorn.entmoot.infrastructure.sandbox.session_execution_log import (
        SessionExecutionLog,
    )
    from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
        SessionNamespaceStore,
    )


def create_executor(
    mode: ExecutionMode,
    tool_gateway: IToolGateway,
    config: EntmootConfig,
    workspace_id: str = "",
    llm_model_factory: "ILLMModelFactory | None" = None,
    offload_storage: "IOffloadStorage | None" = None,
    session_namespace_store: "SessionNamespaceStore | None" = None,
    session_execution_log: "SessionExecutionLog | None" = None,
    message_store: "ISessionStore | None" = None,
    local_tools: "ILocalToolHandler | None" = None,
    agent_context: "IAgentContextProvider | None" = None,
    tool_policy: "IToolPolicy | None" = None,
    map_snapshots: "IMapSnapshotInbox | None" = None,
) -> ScriptExecutor | ChatExecutor:
    """Create an executor for the given execution mode.

    Args:
        mode: Which execution framework to use.
        tool_gateway: Gateway for tool discovery and invocation.
        config: Entmoot configuration for iteration limits, etc.
        workspace_id: Workspace scope (required for CHAT mode tool discovery).
        llm_model_factory: Model-provider factory the agent executors use to
            build Strands models. The composition root injects the concrete
            adapter; falls back to the Bedrock adapter when None.
        offload_storage: Durable storage for context-offloaded payloads.
            Consumed by CHAT mode only — the chat executor backs the strands
            ContextOffloader with it so offload references survive worker
            restarts and resolve across worker replicas. When None (tests),
            chat falls back to the strands facade's in-memory offloader.
        session_namespace_store: Worker-owned cache for cross-turn persistence
            of the lead chat agent's sandbox variables. Consumed by CHAT mode
            only. When None (one-shot/test paths), each turn rebuilds its
            namespace from scratch (prior behaviour).
        local_tools: Handler for script/alert lifecycle verbs, which this
            service now owns the state for. Consumed by SCRIPT and CHAT modes so
            those calls resolve against the local stores instead of routing out
            to a roots MCP server and back. When None, they fall through to the
            gateway (prior behaviour).
        message_store: Chat session/message store (source of truth for the
            conversation transcript). Consumed by CHAT mode only: the executor
            rebuilds prior-turn history — including tool-call / tool-return
            parts — from it instead of trusting the client to round-trip tool
            state. When None (one-shot/test paths), history falls back to
            request.messages (prior behaviour).
        agent_context: Resolves the platform skills and context blocks a chat
            agent build adds for its workspace. Consumed by CHAT mode only.
        tool_policy: Platform per-user tool-call rate limits (per tool, per server
            and global), applied at the sandbox invoker. Consumed by SCRIPT and
            CHAT modes. When None, no limits apply.
        map_snapshots: Mailbox for the browser's replies to ``ui.snapshot()``.
            Consumed by CHAT mode only: a saved script has no browser to ask.

    Returns:
        An executor instance ready for ``run()``.
    """
    # Composition roots inject the model-provider factory; fall back to the
    # Bedrock adapter when not supplied.
    if llm_model_factory is None:
        llm_model_factory = LLMModelFactory(config)

    if mode == ExecutionMode.SCRIPT:
        return ScriptExecutor(
            tool_gateway=tool_gateway,
            config=config,
            local_tools=local_tools,
            tool_policy=tool_policy,
        )
    elif mode == ExecutionMode.CHAT:
        return ChatExecutor(
            tool_gateway=tool_gateway,
            workspace_id=workspace_id,
            effect_tool_timeout=config.chat_effect_tool_timeout,
            llm_model_factory=llm_model_factory,
            debug=config.debug,
            mlops_enabled=config.mlops_enabled,
            sandbox_sdk_scopes=list(config.chat_sandbox_sdk_scopes),
            sandbox_timeout_ms=config.chat_sandbox_timeout_ms,
            worker_sandbox_timeout_ms=config.chat_worker_sandbox_timeout_ms,
            max_spawn_rounds=config.chat_max_spawn_rounds,
            max_total_workers=config.chat_max_total_workers,
            sandbox_knobs=SandboxFactory.knobs_from(config),
            sandbox_catalog_description_max_chars=config.sandbox_catalog_description_max_chars,
            max_parallel_workers=config.chat_max_parallel_workers,
            worker_summary_tail=config.chat_worker_summary_tail,
            worker_max_handed_back_datasets=config.chat_worker_max_handed_back_datasets,
            context_manager=config.chat_context_manager,
            model_context_window=config.model_context_window,
            tool_error_max_tools=config.chat_tool_error_max_tools,
            tool_error_detail_max_chars=config.chat_tool_error_detail_max_chars,
            offload_storage=offload_storage,
            user_message_offload_tokens=config.chat_user_message_offload_tokens,
            session_namespace_store=session_namespace_store,
            session_execution_log=session_execution_log,
            message_store=message_store,
            local_tools=local_tools,
            agent_context=agent_context,
            tool_policy=tool_policy,
            map_snapshots=map_snapshots,
        )
    else:
        raise ValueError(f"Unknown execution mode: {mode!r}")

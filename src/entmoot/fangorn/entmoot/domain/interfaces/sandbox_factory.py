"""Sandbox factory protocol.

Executors that run agent-authored Python (the script executor's code, the chat
agent's ExecutePython tool) need three infrastructure pieces wired together per
request: an MCP tool *invoker* bridging the sandbox's sync calls to the async
gateway, the scoped SDK *namespaces* built on that invoker, and either a *code
executor* (script) or a Strands *execute-python tool* (chat). Without this port
executors would import ``SDKToolInvoker``, ``build_scoped_namespaces``,
``InProcessCodeExecutor``, and ``create_execute_python_tool`` from
infrastructure directly.

``ISandboxFactory`` is the port. It is request-scoped: one instance per
execution, constructed with that request's ``RequestContext`` and the running
event loop (the invoker needs both, and ContextVars don't cross the sandbox's
worker threads). It owns invoker creation so it can also aggregate their call
logs via :meth:`drain_call_logs`.

The concrete ``SandboxFactory`` adapter lives in infrastructure and is injected
at construction (with a lazy default for direct instantiation), mirroring
``ILLMModelFactory``. ``create_execute_python_tool`` returns a Strands ``@tool``;
per the agreed scope we keep that Strands coupling and only remove the
infrastructure-import leak.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

    from fangorn.entmoot.domain.interfaces.code_executor import ICodeExecutor
    from fangorn.entmoot.domain.models.call_log import CallLogEntry
    from fangorn.entmoot.domain.models.sandbox import SandboxConfig, TurnStop


class ISandboxFactory(Protocol):
    """Builds the per-request sandbox pieces executors need to run code.

    Implementations create MCP tool invokers internally (tracking them so
    their call logs can be drained) and assemble SDK namespaces, code
    executors, and the Strands execute-python tool on top.
    """

    def build_namespaces(
        self,
        scopes: list[str],
        *,
        notes_author: str = "agent",
        emit_events: bool = False,
        alert_script_id: str | None = None,
        alert_execution_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a fresh invoker and build the requested SDK namespaces.

        The invoker is tracked so its call log is included in
        :meth:`drain_call_logs`.

        Args:
            scopes: SDK namespace names to instantiate (e.g. ["ml", "data"]).
            emit_events: Surface this invoker's SDK calls as ToolCall/ToolReturn
                events on the response stream. The lead agent opts in; spawned
                workers leave it off so their calls stay in their own
                source-tagged sub-stream.
            notes_author: Role to attribute this agent's notes to when the
                ``"notes"`` scope is requested. The factory owns the one shared
                notes board; each agent gets a view tagged with its role so the
                lead can tell which worker wrote what.
            alert_script_id: The running script's id, bound into the ``alerts``
                scope so a declaration records against it without the agent
                typing an id. ``None`` (chat/authoring) makes declarations
                previews that persist nothing.
            alert_execution_id: The run's execution id, bound into ``alerts`` so
                a declaration links to the run whose lineage explains it.

        Returns:
            Mapping of scope name to namespace object, ready to inject into a
            code executor or execute-python tool.
        """
        ...

    def call_log_for(self, namespaces: dict[str, Any]) -> list[CallLogEntry]:
        """The calls made so far by the invoker behind THIS namespace set.

        Read without draining, so the turn's execution record still receives
        them. Empty when the namespaces aren't a tracked SDK set.
        """
        ...

    def stop_reason_for(self, namespaces: dict[str, Any]) -> TurnStop | None:
        """Why the agent behind THIS namespace set must end its turn, if it must.

        The agent spent its call budget, or kept retrying a refusal. Scopes the
        sandbox hard-stop to one agent so a spawned worker checks only its own
        invoker, never a factory-wide aggregate (which would let one worker stop
        its siblings). None when the namespaces aren't a tracked SDK set.
        """
        ...

    def create_code_executor(
        self,
        sandbox_config: SandboxConfig,
        sdk_namespaces: dict[str, Any],
    ) -> ICodeExecutor:
        """Create a code executor pre-loaded with the given SDK namespaces."""
        ...

    def create_execute_python_tool(
        self,
        sandbox_config: SandboxConfig,
        sdk_namespaces: dict[str, Any],
        thread_pool: ThreadPoolExecutor | None = None,
    ) -> Any:
        """Create the Strands ExecutePython ``@tool`` bound to a code executor.

        Returns a Strands tool object (framework type, intentionally ``Any``).
        """
        ...

    def drain_call_logs(self) -> list[CallLogEntry]:
        """Drain and return the call logs of every invoker built so far."""
        ...


__all__ = ["ISandboxFactory"]

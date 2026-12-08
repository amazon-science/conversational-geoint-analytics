"""Code executor protocol.

A code executor runs agent- or script-authored Python in a persistent
namespace (Jupyter-kernel style: variables survive across ``execute`` calls)
with SDK namespaces pre-injected. The script executor drives one directly;
the ExecutePython tool wraps one internally.

``ICodeExecutor`` is the domain port so the application layer depends on the
behaviour, not on ``infrastructure.sandbox.interpreter.InProcessCodeExecutor``.
``execute`` returns a structurally-typed result (output / success / error) —
the concrete infra ``ExecutionResult`` satisfies it.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ICodeExecutionResult(Protocol):
    """Structural result of one code execution."""

    output: str
    success: bool
    error: str | None


@runtime_checkable
class ICodeExecutor(Protocol):
    """Runs code in a persistent session with injected SDK namespaces.

    Deliberately does NOT expose the underlying namespace as a mutable dict:
    that would bake in the in-process assumption and break a remote backend
    (AgentCore, a container/pod) whose session is serialized, not a live
    Python dict. Callers seed inputs through :meth:`set_variables` instead.
    """

    def set_variables(self, variables: dict[str, Any]) -> None:
        """Bind variables into the session before executing code.

        Backend-agnostic: an in-process executor updates its namespace dict;
        a remote executor serializes and ships these into its session.
        """
        ...

    def execute(self, code: str) -> ICodeExecutionResult:
        """Execute code in the persistent session and return the result."""
        ...

    def cleanup(self) -> None:
        """Release resources. Called when the session ends."""
        ...


__all__ = ["ICodeExecutor", "ICodeExecutionResult"]

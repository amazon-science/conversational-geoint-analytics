"""Entmoot application layer.

Orchestrates domain services to fulfill use cases. No business logic here—just coordination.

Components:
- use_cases/: Individual use case implementations

Agent invocations route to framework executors (ChatExecutor)
via the InvocationService or Valkey worker.
"""

__all__: list[str] = []

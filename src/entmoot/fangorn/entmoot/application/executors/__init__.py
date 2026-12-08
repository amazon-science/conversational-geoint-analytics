"""Isolated execution frameworks for Entmoot agent orchestration.

This module contains self-contained execution frameworks, each designed for
different use cases:

**CHAT** (Strands-based conversational agent):
    Code-native: the agent's only native tools are ``execute_python`` and
    ``spawn``, and it reaches every other capability through the sandbox SDK,
    with streaming events.
    Best for: Interactive exploration, simple queries, conversational use.

Each framework is isolated with its own models, services, and executor.
The ExecutionMode enum determines which framework is used for a given agent.

Usage:
    from fangorn.entmoot.application.executors import (
        # Execution mode selection
        ExecutionMode,

        # CHAT framework
        ChatExecutor,
    )
"""

from fangorn.entmoot.application.executors.chat import ChatExecutor
from fangorn.entmoot.domain.models.agent import ExecutionMode

__all__ = [
    "ExecutionMode",
    "ChatExecutor",
]

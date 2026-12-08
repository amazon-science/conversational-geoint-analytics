"""Shared sandbox infrastructure for code execution.

Provides the code executor and SDK namespace builders behind the
ExecutePython Strands @tool, shared by the chat and script executors.
"""

from fangorn.entmoot.infrastructure.sandbox.sdk_registry import (
    build_scoped_namespaces,
)
from fangorn.entmoot.infrastructure.sandbox.tool import create_execute_python_tool

__all__ = [
    "build_scoped_namespaces",
    "create_execute_python_tool",
]

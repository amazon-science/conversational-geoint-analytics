"""The tool policy must reach the invoker that enforces it.

Every unit test of ``ToolPolicyEnforcer`` and ``SDKToolInvoker`` passes a policy
in by hand, so a dropped link on the way from the composition root to the invoker
leaves them all green while no limit ever applies. Each hop is
pinned here: ``run_worker`` → ``WorkerLoop`` → ``create_executor`` → the executor
→ the ``SandboxFactory`` it builds → ``SDKToolInvoker``.

The executors build their ``SandboxFactory`` deep inside a run that needs a live
gateway and model, so that hop is a source-level check (the same approach as
``test_config_reaches_executor``): the defect is visible in the call itself.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.factory import create_executor
from fangorn.entmoot.application.worker import WorkerLoop
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import ExecutionMode
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.heartwood import RequestContext

_ENTMOOT = Path(__file__).resolve().parents[2] / "fangorn" / "entmoot"
_SANDBOX_FACTORY_CALLERS = [
    _ENTMOOT / "application/executors/chat/executor.py",
    _ENTMOOT / "application/executors/script/executor.py",
]


def _policy() -> MagicMock:
    return MagicMock(name="tool_policy")


def _context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        principal_type="user",
        workspace_id="ws-1",
        auth_token="tok",
    )


class TestFactoryToExecutor:
    @pytest.mark.parametrize("mode", [ExecutionMode.CHAT, ExecutionMode.SCRIPT])
    def test_create_executor_hands_the_policy_to_the_executor(self, mode):
        policy = _policy()
        executor = create_executor(
            mode, MagicMock(), EntmootConfig(), tool_policy=policy
        )
        assert executor._tool_policy is policy

    @pytest.mark.parametrize("mode", [ExecutionMode.CHAT, ExecutionMode.SCRIPT])
    def test_no_policy_means_none_not_a_stale_default(self, mode):
        executor = create_executor(mode, MagicMock(), EntmootConfig())
        assert executor._tool_policy is None


class TestWorkerToExecutor:
    def test_worker_hands_its_policy_to_the_executors_it_builds(self):
        policy = _policy()
        worker = WorkerLoop(
            valkey_client=AsyncMock(),
            agent_store=AsyncMock(),
            xylem_client=AsyncMock(),
            config=EntmootConfig(),
            tool_policy=policy,
        )
        assert worker._create_executor(ExecutionMode.CHAT)._tool_policy is policy
        assert worker._create_executor(ExecutionMode.SCRIPT)._tool_policy is policy


class TestSandboxFactoryToInvoker:
    def test_every_invoker_the_factory_builds_carries_the_policy(self):
        policy = _policy()
        loop = asyncio.new_event_loop()
        try:
            factory = SandboxFactory(MagicMock(), loop, _context(), tool_policy=policy)
            assert factory._new_invoker()._tool_policy is policy
            assert factory._new_invoker(emit_events=True)._tool_policy is policy
        finally:
            loop.close()

    def test_factory_without_a_policy_builds_unrestricted_invokers(self):
        loop = asyncio.new_event_loop()
        try:
            factory = SandboxFactory(MagicMock(), loop, _context())
            assert factory._new_invoker()._tool_policy is None
        finally:
            loop.close()


class TestExecutorBuildsItsFactoryWithThePolicy:
    @pytest.mark.parametrize(
        "path", _SANDBOX_FACTORY_CALLERS, ids=lambda p: p.parent.name
    )
    def test_sandbox_factory_call_passes_tool_policy(self, path: Path):
        tree = ast.parse(path.read_text())
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "SandboxFactory"
        ]
        assert calls, f"{path.name} no longer builds a SandboxFactory"
        for call in calls:
            passed = {keyword.arg for keyword in call.keywords}
            assert "tool_policy" in passed, (
                f"{path.name}:{call.lineno} builds a SandboxFactory without "
                "tool_policy — tool controls would silently not apply"
            )

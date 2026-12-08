"""ScriptExecutor — runs an agent-authored script in the sandbox.

Executes the script's ``code`` in a killable child process. No LLM, no DAG —
deterministic execution. SDK namespaces provide scoped tool access through a
narrow relay to the parent worker's authenticated SDKToolInvoker.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.domain.call_log_outputs import output_refs_from_call_log
from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.domain.script_parameters import substitute_parameters
from fangorn.entmoot.domain.text_truncation import truncate_keep_tail
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SCRIPT_DENIED_TOOL_PATTERNS,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ErrorEvent,
    ResponseEndEvent,
)

if TYPE_CHECKING:
    from fangorn.entmoot.application.buffer import EventBuffer
    from fangorn.entmoot.application.local_tools import LocalToolHandler
    from fangorn.entmoot.config import EntmootConfig
    from fangorn.entmoot.domain.interfaces import ISandboxFactory, IToolGateway
    from fangorn.entmoot.domain.interfaces.tool_policy import IToolPolicy
    from fangorn.entmoot.domain.models.execution_request import ScriptExecutionRequest


def _substitute_params(code: str, params: dict[str, Any]) -> str:
    """Backward-compatible wrapper around the shared token-aware parser."""
    return substitute_parameters(code, params)


async def _publish_failure(
    buffer: "EventBuffer",
    response_id: str,
    *,
    error_type: str,
    message: str,
    start_time: float,
) -> None:
    """Emit the ErrorEvent + failed terminal pair for one failure mode.

    Four failure paths published this identical pair by hand. Centralising it also
    makes the duration stamp structural: the persisted ExecutionRecord reads its
    duration from the TERMINAL metadata, so a hand-rolled terminal that forgets it
    silently records the run as 0ms.
    """
    await buffer.publish(
        ErrorEvent(
            response_id=response_id,
            error_type=error_type,
            message=message,
        )
    )
    await buffer.publish(
        ResponseEndEvent(
            response_id=response_id,
            status="failed",
            metadata={
                "error": message,
                "duration_ms": int((time.perf_counter() - start_time) * 1000),
            },
        )
    )


class ScriptExecutor:
    """Executes an agent-authored script's code in a sandbox.

    Owns a ThreadPoolExecutor because the sandbox relay is synchronous while the
    SDK invoker bridges tool calls back to this worker's event loop. One executor
    instance is shared by every script job a worker runs, so the pool is sized to
    the worker's job concurrency rather than to 1.

    That sizing is load-bearing for throughput. The worker hands out
    ``worker_concurrency`` slots and polls the Valkey stream whenever one is free,
    but with a single pool thread the script bodies queued behind each other
    regardless: N concurrent script jobs ran strictly serially, and under a
    fan-out (the scheduler releasing many due scripts at once) the extra jobs
    aged in the queue until delivery retries began redelivering work that had
    never actually failed.
    """

    def __init__(
        self,
        tool_gateway: "IToolGateway",
        config: "EntmootConfig",
        sandbox_factory: "ISandboxFactory | None" = None,
        local_tools: "LocalToolHandler | None" = None,
        tool_policy: "IToolPolicy | None" = None,
    ) -> None:
        self._tool_gateway = tool_gateway
        # Platform tool controls, applied to every tool call the script makes.
        self._tool_policy = tool_policy
        # One thread per concurrent job this worker will accept. thread_name_prefix
        # so a stuck script body is identifiable in a stack dump.
        # isinstance-guarded because tests construct this with a mock config; a
        # non-int would otherwise size the pool with a MagicMock and fail at
        # construction rather than where the config is wrong.
        concurrency = getattr(config, "worker_concurrency", 1)
        self._pool = ThreadPoolExecutor(
            max_workers=max(1, concurrency) if isinstance(concurrency, int) else 1,
            thread_name_prefix="script-sandbox",
        )
        self._timeout = config.sandbox_timeout_ms / 1000.0
        self._sandbox_knobs = SandboxFactory.knobs_from(config)
        # Request-scoped factory (needs the request's loop + context); when not
        # injected, built lazily in _execute. Kept here for test injection.
        self._sandbox_factory = sandbox_factory
        # Serves script/alert lifecycle verbs in-process. A saved script is denied
        # the lifecycle verbs anyway (SCRIPT_DENIED_TOOL_PATTERNS), so this exists
        # for the READ verbs a script legitimately uses.
        self._local_tools = local_tools

    def close(self) -> None:
        """Release the thread pool. Called by worker on shutdown."""
        self._pool.shutdown(wait=False)

    async def run(
        self,
        request: "ScriptExecutionRequest",
        buffer: "EventBuffer",
    ) -> None:
        # nosemgrep: python.django.security.injection.sql.sql-injection-using-db-cursor-execute.sql-injection-db-cursor-execute
        await buffer.execute(
            self._execute(request, buffer),
            request.execution_timeout,
            request.execution_id,
        )

    async def _execute(
        self,
        request: "ScriptExecutionRequest",
        buffer: "EventBuffer",
    ) -> None:
        script = request.script
        response_id = request.execution_id
        loop = asyncio.get_running_loop()
        start_time = time.perf_counter()

        sandbox_factory = self._sandbox_factory or SandboxFactory(
            self._tool_gateway,
            loop,
            request.context,
            wrap_objects=True,
            denied_patterns=SCRIPT_DENIED_TOOL_PATTERNS,
            invoke_timeout=self._timeout,
            publish=buffer.publish,
            response_id=response_id,
            local_tools=self._local_tools,
            tool_policy=self._tool_policy,
            **self._sandbox_knobs,
        )
        try:
            # Bind THIS script's identity into the ``alerts`` scope so
            # ``alerts.alarm(...)`` in the body records against this script and
            # links to this run's lineage — the agent never types an id. A chat
            # authoring run has no saved script, so it builds namespaces without
            # these and declarations preview instead of persisting.
            sdk_ns = sandbox_factory.build_namespaces(
                script.sdk_scopes,
                emit_events=True,
                alert_script_id=script.id,
                alert_execution_id=response_id,
            )
        except (ValueError, KeyError) as e:
            await _publish_failure(
                buffer,
                response_id,
                error_type="ConfigurationError",
                message=f"Invalid SDK scopes {script.sdk_scopes}: {e}",
                start_time=start_time,
            )
            return

        # The SAME sandbox chat's execute_python uses. A saved script is a
        # persisted execute_python cell, so its execution semantics must not
        # diverge based on whether the code was typed interactively or loaded
        # from a row. The enforcement boundary is therefore identical to chat's:
        # SCRIPT_DENIED_TOOL_PATTERNS at the invoker plus the run-level timeout
        # below. Unifying process-boundary isolation for BOTH paths — hard kill,
        # rlimits, credential wipe — is still future work.
        sandbox = sandbox_factory.create_code_executor(
            SandboxConfig.for_data_science(
                max_execution_time_ms=int(self._timeout * 1000)
            ),
            sdk_ns,
        )

        # Substitution params = the script's saved defaults as the BASE, with this
        # run's parameter_overrides layered on top. Without the saved defaults, a
        # dry-run or scheduled run (which passes no overrides) fails every
        # `$params.<name>` with "Missing required script parameter" — i.e. any
        # parameterized script is unrunnable unattended. Overrides win so a caller
        # can vary a run.
        params = {**(script.params or {}), **(request.parameter_overrides or {})}
        sandbox.set_variables({"params": params})

        try:
            try:
                code = _substitute_params(script.code or "", params)
            except ValueError as e:
                await _publish_failure(
                    buffer,
                    response_id,
                    error_type="ParameterError",
                    message=str(e),
                    start_time=start_time,
                )
                return

            try:
                result = await loop.run_in_executor(self._pool, sandbox.execute, code)
            except (TimeoutError, asyncio.TimeoutError):
                logger.warning(
                    f"Script '{script.name}' timed out", timeout_s=self._timeout
                )
                await _publish_failure(
                    buffer,
                    response_id,
                    error_type="Timeout",
                    message=f"Script timed out after {self._timeout:.0f}s",
                    start_time=start_time,
                )
                return

            if result.output:
                await buffer.publish(
                    ContentEvent(response_id=response_id, content=result.output)
                )

            if not result.success:
                # Surface the REAL traceback on the terminal event, not just
                # "Script failed". scripts.invoke / ExecuteScript read the terminal
                # ResponseEndEvent metadata (not the streamed ErrorEvent), so if
                # the error only rides the ErrorEvent the agent gets an opaque
                # failure and thrashes — re-saving blind because it can't see the
                # Python exception.
                await _publish_failure(
                    buffer,
                    response_id,
                    error_type="ScriptFailed",
                    message=f"Script failed: {result.error}",
                    start_time=start_time,
                )
                return

            # Report what the script produced, derived from the sandbox call log
            # (the datasets its SDK calls persisted), so the run is L2-measurable
            # and the UI can render its outputs.
            output_refs = output_refs_from_call_log(sandbox_factory.drain_call_logs())
            await buffer.publish(
                ResponseEndEvent(
                    response_id=response_id,
                    status="completed",
                    metadata={
                        "script": script.name,
                        "script_id": script.id,
                        "execution_id": response_id,
                        "output_refs": output_refs,
                        "output_ref": output_refs[-1] if output_refs else None,
                        # What the script PRINTED, on the terminal event. It was
                        # already streamed as a ContentEvent, but scripts.invoke /
                        # GetExecutionStatus read the terminal ResponseEndEvent —
                        # so a script whose whole point is `print(count)` returned
                        # a result with no visible answer, and the caller had to
                        # re-query the output dataset to recover a number the run
                        # had already computed. Capped like output_summary's own
                        # 500-char store so a chatty script can't bloat the record;
                        # the cap keeps the TAIL (the last print is the answer).
                        "final_content": truncate_keep_tail(result.output or "", 500),
                        # Wall-clock of the run so the ExecutionRecord (and the
                        # viewport's Recent-runs list) shows a real duration
                        # instead of 0ms.
                        "duration_ms": int((time.perf_counter() - start_time) * 1000),
                    },
                )
            )
        finally:
            sandbox.cleanup()

"""ExecutePython Strands @tool — thin wrapper around CodeExecutor.

Creates a Strands @tool that delegates to a persistent CodeExecutor
instance — an agent's only entry point into the sandbox.
"""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from strands import tool

from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.infrastructure.sandbox.interpreter import (
    INTERRUPTED_ERROR,
    CellInterrupted,
    ExecutionResult,
    clamp_keeping_error,
    create_executor,
)
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import NAMESPACE_REGISTRY
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker

# LLM-facing output budget for a single execute_python call. Printed output
# re-enters the model's context on EVERY call and accumulates across a turn's
# 10-20 calls (and across turns), so it is the dominant driver of context
# growth. ~750 tokens fits a WorkspaceObject repr, a small preview, or the exact
# values the agent needs while keeping 10-20 calls/turn well within budget. An
# 8000-char budget measured ~20-40K tokens of retained stdout per turn and,
# sitting just under the offloader's token threshold, dodged offloading
# entirely; 3000 also lets genuinely large results cross that threshold.
_DEFAULT_MAX_RESULT_CHARS = 3000

# After a timeout the tool asks the cell to stop and waits this long for it to
# do so. A pure-Python loop stops almost at once; a cell blocked in C code (a
# sleep, a socket read, an SDK call) does not, and is then reported as still
# running rather than as stopped.
_INTERRUPT_GRACE_S = 5.0

_NOT_STARTED_MESSAGE = (
    "Another cell is still running in the background (it ran past its time "
    "limit and could not be interrupted); this cell was NOT started. Wait, then retry."
)

_WAITED_NOT_STARTED_MESSAGE = (
    "Waited for the sandbox to free up and it did not; this cell was NOT started. "
    "Wait, then retry."
)

_TRUNCATION_HINT = (
    "\n\n[output truncated at {n} chars. Don't print large data into your "
    "context — compute the exact result you need server-side with a tool "
    "(e.g. obj.sql('SELECT ... LIMIT ...') or an aggregate) and print only "
    "that, or print a small slice / summary. The notebook keeps your variables "
    "between calls, so you don't need to re-print them.]"
)


# Plain ``name = ...`` bindings in a cell; attribute and subscript targets are
# deliberately excluded.
_ASSIGNMENT_PATTERN = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)", re.M)
# Statements that reach the platform. A cell with none of these is pure local
# computation and is not worth a round-trip complaint. Derived from the registry
# so a namespace added or retired cannot leave this detector under-reporting.
# Word-bounded: a bare substring makes ``metadata.get`` look like ``data.`` and
# ``html.parser`` like ``ml.``, which corrupts the very rate this measures.
_SDK_CALL_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(name) for name in NAMESPACE_REGISTRY) + r")\."
)


def _is_independent_sdk_cell(code: str, previous_code: str) -> bool:
    """True if this cell calls the SDK without using the previous cell's results.

    Two consecutive cells that share no data are a round-trip that need not have
    been paid for. Deliberately narrow, because a false positive trains the agent
    to ignore the channel: it fires only when this cell reaches the platform AND
    the previous cell bound at least one name AND none of those names appear here.
    A cell that branches on the previous output, or does only local pandas work,
    does not count.
    """
    if not previous_code or not code:
        return False
    if not _SDK_CALL_PATTERN.search(code):
        return False
    assigned = set(_ASSIGNMENT_PATTERN.findall(previous_code))
    assigned.discard("_")
    if not assigned:
        return False
    return not any(re.search(rf"\b{re.escape(name)}\b", code) for name in assigned)


def create_execute_python_tool(
    sandbox_config: SandboxConfig,
    sdk_namespaces: dict[str, Any],
    thread_pool: ThreadPoolExecutor | None = None,
    max_result_chars: int = _DEFAULT_MAX_RESULT_CHARS,
    invoker: "SDKToolInvoker | None" = None,
    executor: Any | None = None,
):
    """Create a stateful ExecutePython @tool backed by a CodeExecutor.

    Args:
        sandbox_config: Sandbox resource limits and allowed modules.
        sdk_namespaces: Pre-built SDK namespace objects to inject.
        thread_pool: Thread pool for timeout enforcement.
        max_result_chars: LLM-facing output budget; output beyond this is
            truncated with a hint steering toward server-side reduction.
        invoker: The SDKToolInvoker backing ``sdk_namespaces``, when the
            caller wants nested SDK tool events stamped with this step's
            Strands tool_use_id (``source``) so clients can nest them under
            the sandbox step instead of rendering siblings.
        executor: A pre-built code executor to bind the tool to. When supplied,
            it is used as-is (e.g. one already seeded with a prior turn's
            variables for cross-turn persistence); when None, a fresh
            executor is created over ``sdk_namespaces``.

    Returns:
        A Strands @tool function ready to be passed to Agent(tools=[...]).
    """
    if executor is None:
        executor = create_executor(config=sandbox_config, sdk_namespaces=sdk_namespaces)
    pool = thread_pool or ThreadPoolExecutor(max_workers=1)
    # Previous cell's source, for the serialization check. Per-tool (one tool per
    # execution) and deliberately not persisted across turns: the first cell of a
    # new turn has no predecessor to be independent of.
    #
    # Strands dispatches concurrent sync @tool bodies on separate threads, so the
    # read and the replace must be one atomic swap — two cells that each read the
    # same predecessor, or whose writes race, would corrupt the rate this feeds.
    state: dict[str, str] = {"previous_code": ""}
    state_lock = threading.Lock()
    timeout = sandbox_config.max_execution_time_ms / 1000.0

    # A cell that timed out and could not be interrupted. One honest rule for
    # queueing: a new cell is NOT started behind it (it would sit in the pool queue
    # indefinitely); the agent is told at once and can retry. Guarded by
    # ``state_lock``.
    running: dict[str, Future | None] = {"future": None}

    def _clamp(output: str) -> str:
        if len(output) <= max_result_chars:
            return output
        return output[:max_result_chars] + _TRUNCATION_HINT.format(n=max_result_chars)

    def _clamp_result(result: ExecutionResult) -> str:
        output = result.to_str()
        error = result.error
        if not result.success and error and output.endswith(error):
            # Never let the size budget cut the traceback: trim stdout instead.
            return clamp_keeping_error(
                output[: -len(error)].rstrip("\n"), error, max_result_chars
            )
        return _clamp(output)

    def _timeout_message(partial: str, stopped: bool, interrupted: bool = True) -> str:
        if stopped:
            head = (
                f"Cell stopped after {timeout:.0f}s (timeout). Variables assigned "
                "before it stopped remain bound."
            )
        elif not interrupted:
            head = (
                f"Cell exceeded the {timeout:.0f}s timeout and is STILL RUNNING in "
                "the background; it could not be interrupted and may still finish "
                "and assign its results. Its side effects (SDK writes, ingest, "
                "training) may still land. The next cell will not start until it "
                "ends."
            )
        else:
            head = (
                f"Cell exceeded the {timeout:.0f}s timeout and is STILL RUNNING in "
                "the background: it is blocked in a call that could not be "
                "interrupted. It will be stopped as soon as that call returns. "
                "The call's side effects (SDK writes, ingest, training) may still "
                "land, but its result will NOT be assigned and the cell's later "
                "lines will NOT run. The next cell will not start until it ends."
            )
        label = "Output before it stopped" if stopped else "Output so far"
        if partial:
            return f"{head}\n{label}:\n{_clamp(partial)}"
        return f"{head}\n(No output was printed {'before it stopped' if stopped else 'so far'}.)"

    @tool(context=True)
    def execute_python(
        code: str,
        description: str,
        tool_context: Any = None,
    ) -> str | dict[str, Any]:
        """Execute Python in a persistent notebook sandbox.

        Variables persist across calls — like a Jupyter kernel — and, within a
        chat session, across turns too: a handle or result you defined on an
        earlier turn is still bound by name on the next one. So build up your
        analysis incrementally and reuse handles/results from earlier cells or
        turns instead of re-fetching or re-deriving them. (Persistence is
        best-effort; if a name is unexpectedly undefined, just rebuild it.)

        Local libraries (pandas as pd, numpy as np, sklearn, stdlib) operate on
        SMALL, in-memory data — a preview, a handful of rows, quick glue. For
        heavy work on a full dataset, call an SDK method that runs server-side
        and returns a handle (e.g. ``obj.sql(...)``, geo/spatial methods) rather
        than loading the whole dataset locally — the same way you'd query a huge
        table rather than reading every row.

        Use print() only for the small, exact values you need to see; don't
        print large data — it floods your context and is truncated.

        Args:
            code: Python code to execute. Use print() for output.
            description: Brief description of what the code does.

        Returns:
            Execution output (stdout and errors), truncated if very large,
            plus any image an SDK call attached (``ui.snapshot()``).
        """
        logger.debug(
            "execute_python: code submitted",
            description=description,
            code_preview=code[:300],
        )
        # Stamp this step's tool_use_id onto the invoker so the SDK calls the
        # code makes emit ToolCall/ToolReturn events with source=<this step>,
        # letting clients nest them under the sandbox step.
        parent_id: str | None = None
        if tool_context is not None:
            try:
                parent_id = tool_context.tool_use.get("toolUseId")
            except (AttributeError, TypeError):
                parent_id = None
        if invoker is not None and parent_id:
            invoker.set_parent_tool_id(parent_id)

        start = time.monotonic()
        # Claim the predecessor and install this cell in its place before running,
        # not after. Read after the run, the cell is compared against itself:
        # every name it assigns appears in its own source, so the check could
        # never be true and the rate it feeds was always zero. Claiming it up
        # front also covers the timeout path, where returning early would compare
        # the NEXT cell against the cell before last.
        with state_lock:
            previous_code = state["previous_code"]
            state["previous_code"] = code

        images: list[dict[str, Any]] = []
        try:
            started = threading.Event()

            def _run() -> ExecutionResult:
                started.set()
                # On the sandbox thread: images this cell attaches are its own.
                if invoker is not None:
                    invoker.bind_cell(parent_id)
                try:
                    return executor.execute(code)
                except CellInterrupted:
                    return ExecutionResult(success=False, error=INTERRUPTED_ERROR)

            # Check-and-submit is one atomic step: Strands runs concurrent sync
            # tool calls on separate threads, and two of them must not both pass
            # the check and queue behind a stuck cell. Cells that merely overlap
            # (none has timed out) still queue and run in order, as before.
            with state_lock:
                stuck = running["future"]
                if stuck is not None and not stuck.done():
                    logger.warning("execute_python: cell not started, previous running")
                    return _NOT_STARTED_MESSAGE
                future = pool.submit(_run)
            # The clock starts when the cell begins executing, not at submit, so
            # a cell queued behind other work on a shared pool isn't charged. The
            # wait for it to start is itself bounded by the timeout.
            wait_deadline = time.monotonic() + timeout + _INTERRUPT_GRACE_S
            while not started.wait(0.05) and not future.done():
                if time.monotonic() > wait_deadline:
                    if future.cancel():
                        logger.warning("execute_python: queued cell cancelled")
                        return _WAITED_NOT_STARTED_MESSAGE
                    break
            try:
                result = future.result(timeout=timeout)
            except TimeoutError:
                partial = getattr(executor, "current_output", lambda: "")()
                logger.warning(
                    "execute_python: timed out",
                    timeout_s=timeout,
                    tool_use_id=parent_id,
                    workspace_id=getattr(invoker, "workspace_id", None),
                )
                interrupt = getattr(executor, "interrupt", None)
                delivered = bool(interrupt()) if interrupt is not None else False
                try:
                    result = future.result(timeout=_INTERRUPT_GRACE_S)
                except TimeoutError:
                    with state_lock:
                        running["future"] = future
                    # The cell keeps running; an image it attaches later is dropped.
                    if invoker is not None:
                        invoker.abandon_cell(parent_id)
                    logger.error(
                        "execute_python: cell still running after interrupt",
                        timeout_s=timeout,
                        grace_s=_INTERRUPT_GRACE_S,
                        tool_use_id=parent_id,
                        workspace_id=getattr(invoker, "workspace_id", None),
                    )
                    return _timeout_message(
                        partial, stopped=False, interrupted=delivered
                    )
                if result.error == INTERRUPTED_ERROR:
                    if invoker is not None:
                        invoker.abandon_cell(parent_id)
                    logger.warning(
                        "execute_python: cell stopped after timeout",
                        timeout_s=timeout,
                        tool_use_id=parent_id,
                    )
                    return _timeout_message(result.output or partial, stopped=True)
                # It finished on its own just after the deadline: report it as is.
            if invoker is not None:
                images = invoker.take_attached_images(parent_id)
        finally:
            if invoker is not None and parent_id:
                invoker.set_parent_tool_id(None)

        duration_ms = int((time.monotonic() - start) * 1000)
        logger.info(
            "execute_python: completed",
            duration_ms=duration_ms,
            success=result.success,
        )
        # Logged, deliberately NOT surfaced to the agent: the batching decision
        # happens a cell earlier, so a note on an already-paid round-trip offers
        # no move at the moment it lands. Carries enough structure to rate the
        # pattern per workspace without parsing message text.
        if result.success and _is_independent_sdk_cell(code, previous_code):
            logger.info(
                "execute_python: independent consecutive SDK cell",
                tool_use_id=parent_id,
                workspace_id=getattr(invoker, "workspace_id", None),
                description=description,
            )
        output = _clamp_result(result)
        if images:
            # A ToolResult dict, not a string: Strands passes it through as-is,
            # so the image blocks (ui.snapshot()) reach the model in this turn.
            return {
                "status": "success",
                "content": [{"text": output or "(no output)"}, *images],
            }
        return output

    return execute_python

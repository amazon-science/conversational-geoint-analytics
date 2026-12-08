"""Code interpreter — persistent execution environment for agents.

Provides a notebook-like execution environment where variables persist
across calls. The agent can mix local computation (pandas, sklearn) with
SDK calls (ml.train, workspace.schema) in the same code block.

Architecture:
    ICodeExecutor (domain port, domain/interfaces/code_executor.py)
        └── InProcessCodeExecutor  — runs code in the same process
        └── ContainerCodeExecutor  — future: isolated container/pod
        └── AgentCoreCodeExecutor  — future: AWS AgentCore Code Interpreter

Callers build an executor through the create_executor() factory; the
ExecutePython Strands @tool wrapper (tool.py) delegates to its execute() method.
"""

from __future__ import annotations

import builtins
import ctypes
import importlib
import io
import sys
import threading
import traceback
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from fangorn.entmoot.domain.models.sandbox import SandboxConfig
from fangorn.entmoot.domain.text_truncation import truncate_keep_tail
from fangorn.heartwood.logging import logger

# Modules that would open raw network egress. Kept in code, not config, for the
# same reason as the import allowlist: it is a security boundary.
_NETWORK_MODULES: frozenset[str] = frozenset({
    "urllib",
    "urllib3",
    "requests",
    "httpx",
    "aiohttp",
    "http",
    "socket",
    "ssl",
})

_DENIED_BUILTINS: frozenset[str] = frozenset({
    "breakpoint",
    "compile",
    "eval",
    "exec",
    "input",
    "open",
})
"""Builtins no cell has: file access, code evaluation and console input.

Steering, like the import allowlist, not isolation: in-process Python still
reaches the same capabilities through an allowed module's attributes
(``traceback.sys.modules``). Kept in code, not config, so a deployment can't
widen it, and a module on the allowlist must not hand one of these back.
"""

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import ICodeExecutor


INTERRUPTED_ERROR = "Cell interrupted."


class CellInterrupted(BaseException):  # noqa: N818
    """Raised asynchronously inside a running cell to stop it after a timeout.

    Deliberately a ``BaseException`` (not ``Exception``) so a cell's own
    ``except Exception`` blocks cannot swallow it. A bare ``except:`` or
    ``except BaseException`` in user code still can; the caller then reports
    the cell as still running.
    """


def clamp_keeping_error(
    stdout: str,
    error: str,
    limit: int,
) -> str:
    """Fit ``stdout`` + ``error`` into ``limit`` chars without ever cutting the error.

    The exception text is the last thing a failed cell prints and the one thing
    the agent must see, so when space is short the *middle/tail of stdout* is
    dropped, never the traceback. If the traceback alone exceeds the budget its
    last ``limit`` chars are kept (the exception line is last).

    Args:
        stdout: Everything the cell printed before it failed.
        error: The formatted traceback / exception text.
        limit: Maximum total length (excluding the short omission marker).

    Returns:
        ``stdout`` + ``error`` unchanged when it fits; otherwise the head of
        ``stdout``, an omission marker, and the full (or tail of the) error.
    """
    sep = "\n" if stdout else ""
    if len(stdout) + len(sep) + len(error) <= limit:
        return f"{stdout}{sep}{error}"
    error_part = error if len(error) <= limit else "..." + error[-limit:]
    head_budget = max(limit - len(error_part), 0)
    head = stdout[:head_budget]
    omitted = len(stdout) - len(head)
    marker = f"\n[... {omitted} chars of output omitted ...]\n" if omitted else "\n"
    return f"{head}{marker}{error_part}"


class _ThreadRoutingStdout:
    """A process-wide ``sys.stdout`` replacement that routes per thread.

    Installed once as ``sys.stdout``. Each executing thread can push a capture
    buffer; writes on that thread go to its top-of-stack buffer, and writes on
    any other thread (or with no capture active) fall through to the original
    stdout. This replaces the old per-call ``sys.stdout = buf`` swap, which was
    process-global and raced whenever two sandboxes executed at once.

    A per-thread *stack* (not a single buffer) keeps nested captures correct —
    e.g. sandbox code that itself drives another executor on the same thread.
    """

    def __init__(self, base: Any) -> None:
        self._base = base
        self._local = threading.local()

    def _stack(self) -> list[Any]:
        stack = getattr(self._local, "stack", None)
        if stack is None:
            stack = []
            self._local.stack = stack
        return stack

    def push(self, buffer: Any) -> Any:
        self._stack().append(buffer)
        return buffer

    def pop(self, token: Any) -> None:
        stack = self._stack()
        # Defensive: pop the matching frame even if an inner frame leaked.
        if token in stack:
            idx = len(stack) - 1 - stack[::-1].index(token)
            del stack[idx:]

    def _target(self) -> Any:
        stack = self._stack()
        return stack[-1] if stack else self._base

    def write(self, s: str) -> int:
        return self._target().write(s)

    def flush(self) -> None:
        target = self._target()
        if hasattr(target, "flush"):
            target.flush()

    def __getattr__(self, name: str) -> Any:
        # Delegate everything else (encoding, isatty, fileno, …) to the base
        # stream so libraries that introspect stdout still work.
        return getattr(self._base, name)


_router_lock = threading.Lock()
_router: _ThreadRoutingStdout | None = None


def _ensure_stdout_router() -> _ThreadRoutingStdout:
    """Install the thread-routing stdout once and return it.

    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    Idempotent and thread-safe. If ``sys.stdout`` was already replaced by our
    router (the common case after the first call), reuse it; otherwise wrap the
    current stream. We never restore the base — the router is transparent when
    no capture is active, so leaving it installed is harmless.
    """
    global _router
    with _router_lock:
        if isinstance(sys.stdout, _ThreadRoutingStdout):
            _router = sys.stdout
        if _router is None:
            _router = _ThreadRoutingStdout(sys.stdout)
        if sys.stdout is not _router:
            sys.stdout = _router
        return _router


class ExecutionResult(BaseModel):
    """Structured result from code execution."""

    output: str = ""
    success: bool = True
    error: str | None = None

    def to_str(self) -> str:
        """Format as a string for the agent (tool result)."""
        if self.output:
            return self.output
        if self.error:
            return self.error
        return "Code executed successfully (no output)."


class InProcessCodeExecutor:
    """Runs code in the current process with a persistent namespace.

    Variables survive across execute() calls — like a Jupyter kernel.
    SDK namespaces and allowed modules are pre-injected at creation.

    Not an isolation boundary. The guarded ``__import__`` refuses modules off
    the allowed list and a cell has no ``_DENIED_BUILTINS``, which keeps the
    agent on the SDK, but cell code is full in-process Python (C-extension
    libraries like pandas, numpy, sklearn included) and can reach anything the
    worker process can, through an allowed module's attributes. Containing it
    needs a separate process without the worker's credentials.

    Concurrency: multiple executors (one per user/agent request) run their
    ``execute()`` calls on different threads simultaneously. Output capture
    therefore must NOT swap the process-global ``sys.stdout`` — that races
    across users, interleaving one user's prints into another's result and
    leaking the real stdout. Instead a process-wide stdout *router* is
    installed once (see :func:`_ensure_stdout_router`) that dispatches each
    write to a per-thread buffer, falling through to the real stdout on
    threads with no active capture. Each ``execute()`` sets its own buffer for
    the duration of the call, so concurrent executions are fully isolated and
    library output written straight to stdout is captured too.
    """

    def __init__(
        self,  # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        config: SandboxConfig,
        sdk_namespaces: dict[str, Any] | None = None,
    ) -> None:
        self._config = config
        self._max_output = config.max_output_size
        # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        self._namespace = self._build_namespace(sdk_namespaces or {})
        # Names present at construction (builtins, module aliases, SDK objects,
        # help) — the injected surface, NOT user state. Snapshotting for
        # cross-turn persistence (#701) diffs against this set so only variables
        # the agent defined are captured; the injected surface is rebuilt fresh
        # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        # each turn and must never be carried forward (its SDK objects bind a
        # request-scoped invoker/event loop).
        self._initial_keys = frozenset(self._namespace)
        # Live state of the cell being run, so a caller on another thread can
        # read partial output and interrupt it. Guarded by ``_state_lock`` so an
        # interrupt can never be injected after the cell has finished.
        self._state_lock = threading.Lock()
        self._worker_ident: int | None = None
        self._current_capture: io.StringIO | None = None

    def current_output(self) -> str:
        """Return what the running cell has printed so far ("" when idle)."""
        capture = self._current_capture
        return capture.getvalue() if capture is not None else ""

    def interrupt(self) -> bool:
        """Ask the running cell to stop by raising ``CellInterrupted`` in it.

        Uses ``PyThreadState_SetAsyncExc`` on the thread currently running THIS
        executor's cell only (the ident recorded by ``execute``), never an
        arbitrary thread. The exception is delivered between bytecodes, so a cell
        blocked in C code (``time.sleep``, a socket read, an SDK call) is not
        stopped until that call returns.

        Returns:
            True if an interrupt was delivered to a running cell, else False.
        """
        with self._state_lock:
            ident = self._worker_ident
            if ident is None:
                return False
            count = ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(ident), ctypes.py_object(CellInterrupted)
            )
            if count > 1:
                # Hit more than one thread state: undo, per the CPython docs.
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(ident), None)
                return False
            return count == 1

    def execute(self, code: str) -> ExecutionResult:
        """Execute code in the persistent namespace.

        Args:
            code: Python code to execute. Use print() for output.

        Returns:
            ExecutionResult with output, success flag, and error details.
        """
        try:
            return self._execute(code)
        except CellInterrupted:
            # An interrupt that landed outside the cell body (a race at the very
            # edge of the call). The cell is over either way.
            return ExecutionResult(
                output=self._truncate(self.current_output()),
                success=False,
                error=INTERRUPTED_ERROR,
            )

    def _execute(self, code: str) -> ExecutionResult:
        # Per-thread stdout capture via the shared router — no global swap, so
        # concurrent executors on other threads are unaffected.
        router = _ensure_stdout_router()
        captured = (
            io.StringIO()
        )  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
        token = router.push(captured)
        with self._state_lock:
            self._current_capture = captured
            self._worker_ident = threading.get_ident()
        try:
            # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
            exec(  # noqa: S102  # nosec B102 -- runs agent cell code by design; not isolated
                compile(code, "<execute_python>", "exec"),
                self._namespace,
            )
            output = captured.getvalue()
            result = ExecutionResult(output=self._truncate(output), success=True)
        except CellInterrupted:
            result = ExecutionResult(
                output=self._truncate(captured.getvalue()),
                success=False,
                error=INTERRUPTED_ERROR,
            )
        except Exception as exc:
            output = captured.getvalue()
            tb = self._format_user_traceback(exc)
            result = ExecutionResult(
                output=clamp_keeping_error(output, tb, self._max_output),
                success=False,
                error=tb,
            )
        finally:
            # After this block no interrupt can be injected for this cell.
            try:
                with self._state_lock:
                    self._worker_ident = None
                    self._current_capture = None
            finally:
                router.pop(token)
        return result

    @staticmethod
    def _format_user_traceback(exc: BaseException) -> str:
        """Format a traceback showing only the agent's own code frames.

        A raw ``traceback.format_exc()`` surrounds the agent's own cell with
        this sandbox's internal frames — the ``exec`` glue *above* the cell and,
        when the cell calls an SDK method that raises, the SDK's *own* call stack
        *below* it (``invoker.py:_guided`` → ``analytics.py:preview`` →
        ``invoker.py:coerce_ref`` …). Both carry absolute ``/app/src/...`` paths
        that re-enter the model's context on every failed cell and misdirect it
        toward the SDK internals instead of the actual problem — the exception
        message — feeding pointless retry loops (a measured driver of context
        explosion + thrash).

        So we keep ONLY the agent's own ``<execute_python>`` frames (its cell,
        plus any helper it defined in the notebook) and always append the
        exception itself. The exception's *message* is where the actionable
        detail lives — ``coerce_ref``'s "pass a dataset id", ``_guided``'s
        signature hint — so trimming the frames loses nothing the agent can act
        on. If no user frame is found (e.g. a compile error before entry), fall
        back to the full traceback rather than hide it.
        """
        user_frames = [
            frame
            for frame in traceback.extract_tb(exc.__traceback__)
            if frame.filename == "<execute_python>"
        ]
        if not user_frames:
            return traceback.format_exc()
        parts = ["Traceback (most recent call last):\n"]
        parts.extend(traceback.StackSummary.from_list(user_frames).format())
        parts.extend(traceback.format_exception_only(type(exc), exc))
        return "".join(parts)

    def set_variables(self, variables: dict[str, Any]) -> None:
        """Bind variables into the persistent namespace before execution."""
        self._namespace.update(variables)

    def snapshot_user_variables(self) -> dict[str, Any]:
        """Return a shallow copy of the agent's user-defined variables (#701).

        Excludes the injected surface captured at construction (builtins,
        module aliases, SDK namespace objects, ``help``) and dunder names, so
        the result is only what the agent bound during the turn — the slice
        safe to carry into the next turn. Values are the same objects (by
        reference), not deep-copied; the caller detaches any invoker-bound
        handles before storing so no dead event loop is retained.

        Backend-agnostic in spirit (a remote executor would serialise the same
        slice) but kept off :class:`ICodeExecutor` — the port deliberately hides
        the raw namespace; this returns a filtered copy, not the live dict.
        """  # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        return {
            name: value
            for name, value in self._namespace.items()
            if name not in self._initial_keys and not name.startswith("__")
        }

    def cleanup(self) -> None:
        """Clear the namespace to release references."""
        self._namespace.clear()  # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import

    @property
    def namespace(self) -> dict[str, Any]:
        # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        """The live execution namespace (in-process detail, for inspection/testing).

        Not part of the ICodeExecutor contract — use set_variables() to seed
        inputs. Exposed here only for in-process inspection and tests.
        """
        return self._namespace

    def _truncate(self, text: str) -> str:
        # Keep the tail: a script's answer is its last print.
        return truncate_keep_tail(text, self._max_output)

    def _build_namespace(
        self,
        sdk_namespaces: dict[str, Any],
    ) -> dict[str, Any]:
        """Build the persistent execution namespace.

        The guarded ``__import__`` returns what the builtin returns: the
        top-level package when there is no fromlist, which ``import a.b.c``
        binds as ``a`` and ``import a.b.c as m`` walks down to ``a.b.c``, and
        the submodule itself for ``from a.b.c import x``, which reads ``x`` off
        it.

        Importing an SDK namespace by its name binds the object the cell
        already holds, so it reaches nothing the cell could not. A namespace is
        an object, not a package, so a dotted import under one is refused.
        """
        allowed_names = {m.name for m in self._config.allowed_modules}

        def guarded_import(
            name: str,
            _globals: dict | None = None,
            _locals: dict | None = None,
            _fromlist: tuple = (),
            _level: int = 0,  # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
        ) -> Any:
            if name in sdk_namespaces:
                return sdk_namespaces[name]
            top_level = name.split(".")[0]
            if top_level not in allowed_names:
                # A blocked HTTP import is a legitimate need with a working
                # answer — name the fetch tool instead of only refusing.
                if top_level in _NETWORK_MODULES:
                    raise ImportError(
                        f"Import of '{name}' is not allowed — the sandbox does not "
                        "make raw network calls. For a geospatial or tabular "
                        "SOURCE, use data.sources: dir(data.sources) lists what is "
                        "already connected and data.sources.search('...') ranks "
                        "them by keyword — that is usually what you want instead "
                        "of a raw HTTP request. To reach a registered tool "
                        "directly, call tools.call('<server-id>_<ToolName>', ...)."
                    )
                # Steer the common dead-end: agents reach for ``import inspect``
                # (or ``importlib``) to discover an SDK namespace's methods, hit
                # this guard, then thrash. The SDK ships that capability without
                # an import — point them at it so the failed import self-heals in
                # one step instead of turning into a retry loop.
                # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
                if top_level in ("inspect", "importlib", "pydoc"):
                    raise ImportError(
                        f"Import of '{name}' is not allowed. To discover SDK "
                        "methods/signatures use the pre-imported help(): "
                        "help() lists every namespace, help(spatial) shows one "
                        "namespace's methods with signatures + docs. No import "
                        "needed."
                    )
                if top_level in sdk_namespaces:
                    attribute = name.split(".", 1)[1]
                    raise ImportError(
                        f"'{top_level}' is an SDK object, not a package, so "
                        f"'{attribute}' is an attribute of it, not a module: "
                        f"`import {top_level}` (it is already in scope) and use "
                        f"{name}."
                    )
                raise ImportError(f"Import of '{name}' is not allowed")
            # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
            module = importlib.import_module(name)
            return module if _fromlist else sys.modules[top_level]

        safe_builtins = {
            name: value
            for name, value in builtins.__dict__.items()
            if name not in _DENIED_BUILTINS
        }
        safe_builtins["__import__"] = guarded_import

        namespace: dict[str, Any] = {"__builtins__": safe_builtins}

        for module in self._config.allowed_modules:
            try:
                # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
                imported = importlib.import_module(module.name)
                name = module.alias or module.name
                namespace[name] = imported
            except ImportError:
                logger.warning(f"Module {module.name} not available")

        namespace.update(sdk_namespaces)

        return namespace


def create_executor(
    config: SandboxConfig,
    sdk_namespaces: dict[str, Any] | None = None,
) -> ICodeExecutor:
    """Factory for creating code executors.

    Routes based on ``config.mode``:
    - UNRESTRICTED: InProcessCodeExecutor (plain exec, C-extension libs OK)
    - CONTAINER: Not yet implemented (future: isolated pod/sidecar)
    """
    if config.mode.value == "container":
        raise NotImplementedError("Container-based code executor is not yet available.")
    return InProcessCodeExecutor(config=config, sdk_namespaces=sdk_namespaces)

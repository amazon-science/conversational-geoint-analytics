"""Structural contract: every executor stamps duration_ms on its terminals.

Behavioural tests cover one executor at a time and only the paths a fixture
happens to reach. This guards the CONTRACT across all of them, including one
added tomorrow:

    persistence._flush reads `meta.get("duration_ms", 0)` off the TERMINAL event.
    It never measures anything itself. An executor that publishes a terminal
    without the stamp therefore records the run as 0ms, silently.

That bug shipped twice. First the worker called `_finalize` without the value, so
the plans viewport showed "Duration 0ms" for a run that took 16 seconds. Then
chat never stamped it at all: all 82 completed chat records in a live cluster
read 0ms while their real wall-clock p50 was 27 seconds. Nothing failed — the
field just defaulted.

This is a source-level test on purpose. Driving every terminal path of every
executor behaviourally needs an LLM, a sandbox, and a Valkey buffer; asserting
that each `ResponseEndEvent(...)` construction site is accompanied by a duration
stamp needs neither, and it cannot be satisfied by a passing happy path.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

import fangorn.entmoot

# Executor modules that publish a terminal event. Discovered rather than
# hardcoded so a NEW executor is covered the day it lands.
_APPLICATION_DIR = Path(inspect.getfile(fangorn.entmoot)).parent / "application"
_EXECUTOR_DIR = _APPLICATION_DIR / "executors"

# Non-executor modules that publish their own terminal on behalf of a run that
# never produced one (graceful timeout, worker fallback). Named explicitly: they
# sit outside the executor tree, so discovery would not reach them.
_NON_EXECUTOR_TERMINAL_MODULES = (
    _APPLICATION_DIR / "buffer.py",
    _APPLICATION_DIR / "worker.py",
)


def _modules_publishing_terminals() -> list[Path]:
    """Modules that PUBLISH a terminal to the event buffer.

    A module that merely *yields* a ResponseEndEvent (``strands_adapter``, a pure
    generator over the Strands stream) is excluded: its consumer stamps the event
    before publishing it, so requiring a clock there would be a false positive.
    The discriminator is a buffer write — that is the point at which the event
    becomes the one persistence reads.
    """
    found = []
    for path in sorted(_EXECUTOR_DIR.rglob("*.py")):
        text = path.read_text()
        if "ResponseEndEvent(" not in text:
            continue
        if "buffer.publish" not in text and "await publish" not in text:
            continue
        found.append(path)
    return found + list(_NON_EXECUTOR_TERMINAL_MODULES)


def _terminal_call_lines(tree: ast.AST) -> list[ast.Call]:
    """Every `ResponseEndEvent(...)` construction in a module."""
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name == "ResponseEndEvent":
                calls.append(node)
    return calls


def test_discovery_finds_the_known_executors():
    """Guard the guard: if discovery silently matches nothing, this file is inert."""
    names = {p.name for p in _modules_publishing_terminals()}
    assert {"executor.py"} <= names
    assert len(_modules_publishing_terminals()) >= 2, (
        "expected at least the chat and script executors to publish terminals"
    )


@pytest.mark.parametrize(
    "module_path",
    _NON_EXECUTOR_TERMINAL_MODULES,
    ids=lambda p: p.name,
)
def test_non_executor_terminal_modules_still_publish_terminals(module_path: Path):
    """An explicitly listed module that stops constructing terminals is stale."""
    assert "ResponseEndEvent(" in module_path.read_text()


@pytest.mark.parametrize(
    "module_path",
    _modules_publishing_terminals(),
    ids=lambda p: str(p.relative_to(_APPLICATION_DIR)),
)
def test_module_measures_elapsed_time(module_path: Path):
    """A module that publishes a terminal must measure elapsed time.

    `time.perf_counter()` is the wall-clock source every executor uses. Its
    absence in a module that publishes terminals means that module cannot be
    stamping a real duration.
    """
    text = module_path.read_text()
    assert "perf_counter()" in text, (
        f"{module_path.name} publishes a terminal but never reads a clock — its "
        "runs will persist as 0ms"
    )


@pytest.mark.parametrize(
    "module_path",
    _modules_publishing_terminals(),
    ids=lambda p: str(p.relative_to(_APPLICATION_DIR)),
)
def test_terminals_are_accompanied_by_a_duration_stamp(module_path: Path):
    """Each terminal construction sits within reach of a duration stamp.

    Checked per-construction rather than per-file: a module could stamp one
    terminal and forget three others, which is exactly the shape of the original
    bug (the success path was stamped; the error paths were not).

    The window is deliberately generous — a terminal may take its metadata from a
    dict or model built a few lines earlier. This catches an UNSTAMPED terminal,
    not stylistic placement.
    """
    text = module_path.read_text()
    lines = text.splitlines()
    tree = ast.parse(text)

    calls = _terminal_call_lines(tree)
    assert calls, f"{module_path} matched on text but has no parsed call"

    for call in calls:
        start = max(0, call.lineno - 30)
        end = min(len(lines), (call.end_lineno or call.lineno) + 5)
        window = "\n".join(lines[start:end])
        assert "duration_ms" in window, (
            f"{module_path.name}:{call.lineno} constructs a ResponseEndEvent with no "
            "duration_ms in scope — the persisted ExecutionRecord will read 0ms for "
            "this path"
        )


def test_persistence_reads_duration_from_terminal_metadata():
    """Pins the coupling this whole file exists to protect.

    If persistence ever starts measuring duration itself, these source-level
    assertions become the wrong guard and should be deleted rather than kept as
    decoration.
    """
    from fangorn.entmoot.application import persistence

    source = Path(inspect.getfile(persistence)).read_text()
    assert 'meta.get("duration_ms"' in source, (
        "persistence no longer reads duration_ms off the terminal event — revisit "
        "this contract test"
    )

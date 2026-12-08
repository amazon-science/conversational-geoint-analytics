"""Deterministic, non-LLM diagnostics for eval results.

These checks classify *mechanical* failures before (and independent of) the LLM
judge, so a swallowed tool error, an infra outage, a context collapse, or a
hallucination is labelled as such instead of all showing up as one
"task abandoned" red. They run on signals the harness already captures — the
final answer, the tool calls with their outputs/status, and the model's stop
reason — so they cost nothing and are reproducible.

Taxonomy (mirrors the ``/diagnose`` skill):
    INCOMPLETE   — the model turn ended on a non-clean stop reason
    INFRA        — a tool failed for environmental reasons (missing bucket, timeout)
    CODE         — a tool failed with a server-side bug (bad SQL bind, type error)
    TOOL         — the model called an unknown tool or a tool errored on bad input
    CONTEXT      — the answer collapsed into a persona greeting / task punt
    HALLUCINATION— the answer cites specifics with no successful data retrieval
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Collection
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SDK_TOOL_ERROR,
    SDK_TOOL_FAILED,
    SDK_TOOL_TIMED_OUT,
)
from packages.tests.eval.harness.results.models import ToolFailure

# Stop reasons that represent a clean end of the final model turn.
CLEAN_STOP_REASONS = frozenset({"end_turn", "stop_sequence", None})

# Failure classes, highest remediation priority first.
INCOMPLETE = "INCOMPLETE"
INFRA = "INFRA"
CODE = "CODE"
TOOL = "TOOL"
CONTEXT = "CONTEXT"
MALFORMED = "MALFORMED"
HALLUCINATION = "HALLUCINATION"
THRASH = "THRASH"

# Classes confident enough to short-circuit the LLM judge and force a fail.
# MALFORMED (the model emitting its own tool-call scaffolding) is always-hard:
# it is raw model instability, not something to grade on quality. THRASH is
# advisory only — a run can loop redundantly and still reach a correct answer,
# so it is measured/surfaced but left for the judge to weigh.
HARD_FAILURE_CLASSES = frozenset({INCOMPLETE, INFRA, CODE, TOOL, CONTEXT, MALFORMED})

# A tool called this many times with byte-identical arguments is looping with
# no new information — the visible signature of no-progress thrashing.
_THRASH_DUPLICATE_THRESHOLD = 3

# Literal tool-call scaffolding the model leaks under load (template
# placeholders emitted as real tool names), each rejected by the gateway.
_MALFORMED_TOOL_PATTERNS = (
    "$tool_name",
    "$function_name",
    "$parameter_name",
    "$unknown_tool",
    "invalid tool name pattern",
)

# Tool-derived classes a model can plausibly recover from: a transient infra
# blip (a timeout a retry cleared), a single bad tool call it routed around, or
# a server-side error it worked past. These only hard-fail when the run did NOT
# recover (see ``_recovered``). This matters because the sandbox surfaces
# *every* tool error — transient timeouts included — as a Python traceback in
# an ``execute_python`` result, so a bare traceback is not by itself proof of a
# fatal server bug. The remaining hard classes — INCOMPLETE and CONTEXT — always
# short-circuit: a broken stop reason or a persona/punt collapse means the run
# never coherently finished, regardless of what tools did along the way.
_RECOVERABLE_CLASSES = frozenset({INFRA, CODE, TOOL})

# Substrings in a tool output that indicate an environmental (INFRA) failure.
_INFRA_MARKERS = (
    "nosuchbucket",
    "timed out",
    "timeout",
    "connecterror",
    "connection refused",
    "serviceunavailable",
    "service unavailable",
    "expiredtoken",
    "econnrefused",
    # The gateway could not reach a registered server (it is down or erroring).
    "server unreachable",
    # A whole MCP server being unreachable / not registered is an environmental
    # outage, not a model mistake (e.g. "ToolNotFoundError: Server roots-geospatial-location
    # not found" when the Geocode server is down). It still hard-fails when the
    # run cannot recover — it is surfaced and counted, never ignored.
    "toolnotfounderror",
)

# Infra markers that need a pattern rather than a substring. The gateway names
# the missing server in the message ("Server roots-geospatial-location not found"). Used to
# decide that a call FAILED; whether it is INFRA is decided by _classify_failure
# (below).
_INFRA_PATTERNS = (
    re.compile(r"\bserver(?: \S+)? not found\b"),
    # A bare HTTP 503, not "503" inside an id: successful results carry ids
    # like cedar-e2df92f0503f, which a substring match counted as an outage.
    re.compile(r"(?<![\w-])503(?![\w-])"),
)

# "Server <name> not found" is only an environmental outage when <name> is a
# real server. The gateway emits the same message for a name the agent made up
# ("esri_server_1_QueryFeatureService" -> "Server esri not found",
# "document_parse" -> "Server document not found"), and that is the agent
# calling a tool that does not exist — TOOL, not INFRA.
_SERVER_NOT_FOUND = re.compile(r"\bserver (?P<name>[^\s'\":,]+) not found\b")

# Messages that mean the called tool name itself does not exist — including a
# real server asked for a tool it does not have ("Tool ExtractText not found on
# server roots-platform-artifacts").
_UNKNOWN_TOOL_MARKERS = (
    "invalid tool name",
    "unknown tool",
    "tool not found",
)
_TOOL_NOT_ON_SERVER = re.compile(r"\btool \S+ not found on server\b")


def _is_invented_tool_name(tool: str) -> bool:
    """A "tool name" that cannot be a tool at all, e.g. a URL the agent passed."""
    return "://" in tool or "/" in tool


# Every MCP server the platform defines, enabled or not — the component
# catalog that the charts deploy from. A disabled server (roots-geospatial-location) is
# still a real one, so its "not found" is a deployment outage (INFRA), while a
# name outside the catalog (roots-pdf, roots-documents) is invented. The eval
# image copies this file to the same relative path (job/Dockerfile).
_COMPONENT_CATALOG = (
    Path(__file__).resolve().parents[3] / "infrastructure/config/components.yaml"
)

# Servers built into the platform rather than deployed as components.
_BUILTIN_SERVER_SHAPE = re.compile(r"^(?:xylem|entmoot)-[a-z0-9][a-z0-9-]*$")

# Last resort when the catalog cannot be read: the platform's server naming
# shape (roots-*, esri-server-N, ogc-server-*). Looser than the catalog — it
# accepts invented roots-* names — so it is only used without one.
_REAL_SERVER_SHAPE = re.compile(
    r"^(?:(?:roots|xylem|entmoot)-[a-z0-9][a-z0-9-]*"
    r"|(?:esri|ogc)-server-[a-z0-9][a-z0-9-]*)$"
)


@lru_cache(maxsize=1)
def platform_servers() -> frozenset[str] | None:
    """Server names in the component catalog, or None if it is unavailable."""
    try:
        data = yaml.safe_load(_COMPONENT_CATALOG.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return None
    components = data.get("components")
    if not isinstance(components, dict):
        return None
    return frozenset(str(name).lower() for name in components)


def server_of(tool: str) -> str:
    """Server prefix of a qualified tool name (``roots-geospatial-location_Geocode``)."""
    return tool.split("_", 1)[0] if "_" in tool else ""


def is_real_server(
    name: str,
    *,
    known_servers: Collection[str] | None = None,
    used_servers: Collection[str] = (),
) -> bool:
    """Whether ``name`` is an actual Fangorn server rather than an invented one.

    Real if any of: it is in the run's registered-server list (Xylem's
    ``GET /api/v1/gateway/servers``, fetched once per live run); it is in the
    platform component catalog (covers servers that are defined but disabled
    or down, so not registered); it is a built-in (xylem-*, entmoot-*); or a
    tool call in the same result reached it successfully. Only when the
    catalog cannot be read does the looser naming shape stand in for it.

    Args:
        name: Server name from the gateway error.
        known_servers: Registered server ids/names, or None if unknown.
        used_servers: Servers reached by a successful call in the result.

    Returns:
        True if a failure naming this server is an outage, not agent misuse.
    """
    lowered = name.lower()
    if known_servers is not None and lowered in {s.lower() for s in known_servers}:
        return True
    if lowered in {s.lower() for s in used_servers}:
        return True
    if _BUILTIN_SERVER_SHAPE.match(lowered):
        return True
    catalog = platform_servers()
    if catalog is None:
        return bool(_REAL_SERVER_SHAPE.match(lowered))
    return lowered in catalog


# Substrings indicating a server-side code/data bug surfaced through a tool.
_CODE_MARKERS = (
    "expected str, got list",
    "invalid input for query",
    "traceback (most recent call last)",
    "typeerror",
    "keyerror",
    "attributeerror",
)

# Substrings indicating the model misused tools / a tool rejected input.
_TOOL_MARKERS = (
    "unknown tool",
    "error executing tool",
    "tool not found",
    "validation error",
    "could not read data",
)

# Persona-reset openers — the agent re-introducing itself. An answer that OPENS
# with one of these can be a valid capability-boundary declination ("I'm Fangorn
# ... not a navigation service, but I can ..."); every other punt below is always
# task abandonment. Kept separate so the boundary exemption only applies to a
# scoped self-introduction (see detect_context_collapse).
_PERSONA_PATTERNS = (
    r"\bi'?m fangorn\b",
    r"\bi am fangorn\b",
)

# Phrases that mean the agent abandoned the task and reset to its persona or
# punted the question back to the user — the visible tail of context collapse.
_COLLAPSE_PATTERNS = (
    *_PERSONA_PATTERNS,
    r"what would you like to (explore|analyze|do)",
    r"how can i help",
    r"what aspect interests you",
    r"could you (describe|tell me) what",
    r"i'?m experiencing a technical issue",
    r"what data or analysis you'?d like",
)

# Numbers that look like cited findings (decimals or unit-bearing), not tool
# indices or years.
_SPECIFIC_NUMBER = re.compile(
    r"\b\d+\.\d+\b|\b\d+\s?(?:°c|%|km|kg|hours?|knots?)\b", re.I
)


def _has_infra_marker(text: str) -> bool:
    """Whether lowercased ``text`` names an environmental failure."""
    return any(m in text for m in _INFRA_MARKERS) or any(
        p.search(text) for p in _INFRA_PATTERNS
    )


def _output_text(call: dict[str, Any]) -> str:
    """Best-effort string of a tool call's output payload."""
    out = call.get("output")
    if out is None:
        out = call.get("result")
    return "" if out is None else str(out)


# A sandbox thrash-guard refusal (#611) is INTENTIONAL backpressure, not a
# failure: the invoker deliberately short-circuits a no-progress loop and the
# agent is expected to adapt. It raises a RuntimeError (rendered with a
# "Traceback" header), which would otherwise trip the _CODE_MARKERS below and be
# miscounted as a server bug — hard-failing a recoverable run. Recognize the
# invoker's stable marker and exclude it. Kept in sync with
# ``SDKToolInvoker._THRASH_GUARD_MARKER``.
_THRASH_GUARD_MARKER = "[sandbox-thrash-guard]"

# The code-native agent's PRIMARY tool. Its output is sandbox STDOUT, which
# legitimately contains Python tracebacks the agent then recovers from (a bad
# column name, a KeyError it fixes next cell) — a notebook prints exceptions, it
# doesn't crash the run. So a traceback/TypeError/KeyError substring in an
# ``execute_python`` result is NOT a server bug the way the same string in an MCP
# tool result would be. Inferring INFRA/CODE/TOOL failure from this cell's stdout
# substrings hard-fails recovered runs (observed: a flawless schema-inspection
# answer scored 0.0 because one exploratory cell printed a traceback). We instead
# trust the cell's real ``status`` for execute_python.
_SANDBOX_CELL_TOOL = "execute_python"

# A tool called FROM a sandbox cell (``geo.geocode(...)``) fails by raising one
# of the SDK invoker's fixed wrappers into the cell, so the failure shows up only
# in the cell's stdout — the SDK sub-call record carries no output or status.
# Unlike an ordinary notebook traceback these are tool failures, not the agent's
# own code errors, so they are counted despite the execute_python exemption.
# The prefixes come from the invoker (``format_sdk_tool_failure``): transport
# failure, no response in time, and an error result from the tool.
_SDK_FAILURE = re.compile(
    rf"(?P<kind>{re.escape(SDK_TOOL_FAILED)}|{re.escape(SDK_TOOL_TIMED_OUT)}"
    rf"|{re.escape(SDK_TOOL_ERROR)}) \((?P<tool>[^)\s]+)\)(?: \[[^\]\n]*\])?: "
    r"(?P<message>[^\n]*)"
)

# Longest error text kept on a ToolFailure.
_FAILURE_MESSAGE_CHARS = 200

# Tools whose successful output is DOCUMENTATION, so error-marker substrings in it
# are teaching material, not a failure. ``skills`` returns the script-authoring
# playbook, which names ``AttributeError`` while explaining a self-heal — that
# single word made the classifier report "tool skills failed (server bug)" and
# hard-fail an otherwise clean run. Same reasoning as the execute_python exemption
# above: judge these by their real ``status``, never by substrings in their body.
_DOC_TOOLS = frozenset({"skills"})


def _returns_documentation(call: dict[str, Any]) -> bool:
    """Whether this tool's output is prose we must not substring-scan."""
    return str(call.get("name", "")) in _DOC_TOOLS


def _is_sandbox_cell(call: dict[str, Any]) -> bool:
    return str(call.get("name", "")) == _SANDBOX_CELL_TOOL


def _is_error_call(call: dict[str, Any]) -> bool:
    text = _output_text(call).lower()
    # A guard refusal is expected control flow, not a tool failure.
    if _THRASH_GUARD_MARKER in text:
        return False
    status = str(call.get("status", "")).lower()
    if status in ("error", "failed"):
        return True
    # An execute_python cell's stdout traceback is recoverable notebook output,
    # not a failed call — judge it only by its real status (handled above). Same
    # for a tool whose payload is documentation.
    if _is_sandbox_cell(call) or _returns_documentation(call):
        return False
    return _has_infra_marker(text) or any(
        m in text for m in (*_CODE_MARKERS, *_TOOL_MARKERS)
    )


def _classify(text: str) -> str:
    """Failure family for lowercased error ``text`` (INFRA > CODE > TOOL)."""
    if _has_infra_marker(text):
        return INFRA
    if any(m in text for m in _CODE_MARKERS):
        return CODE
    return TOOL


def _classify_failure(
    text: str, real_server: Callable[[str], bool]
) -> tuple[str, bool]:
    """Failure family and unknown-tool flag for lowercased error ``text``.

    A missing server is INFRA only if ``real_server`` says it exists; a missing
    invented server, or a rejected tool name, is the agent calling a tool that
    does not exist (TOOL, unknown). Everything else falls through to _classify.
    """
    if _TOOL_NOT_ON_SERVER.search(text):
        return TOOL, True
    missing = _SERVER_NOT_FOUND.search(text)
    if missing:
        if real_server(missing.group("name")):
            return INFRA, False
        return TOOL, True
    if any(m in text for m in _UNKNOWN_TOOL_MARKERS):
        return TOOL, True
    return _classify(text), False


def _sdk_failures(
    call: dict[str, Any], real_server: Callable[[str], bool]
) -> list[ToolFailure]:
    """Tool failures raised through the SDK into a sandbox cell's output."""
    failures = []
    for match in _SDK_FAILURE.finditer(_output_text(call)):
        message = match.group("message").strip()
        if _THRASH_GUARD_MARKER in message:
            continue
        timed_out = match.group("kind") == SDK_TOOL_TIMED_OUT
        tool = match.group("tool")
        if timed_out:
            failure_class, unknown = INFRA, False
        elif _is_invented_tool_name(tool):
            failure_class, unknown = TOOL, True
        else:
            failure_class, unknown = _classify_failure(message.lower(), real_server)
        failures.append(
            ToolFailure(
                tool=tool,
                failure_class=failure_class,
                message=(f"timed out after {message}" if timed_out else message)[
                    :_FAILURE_MESSAGE_CHARS
                ],
                via="sdk",
                unknown_tool=unknown,
            )
        )
    return failures


def collect_tool_failures(
    tool_calls: list[dict[str, Any]],
    *,
    known_servers: Collection[str] | None = None,
) -> list[ToolFailure]:
    """Every failed tool call in a run, structured and deduplicated.

    Direct failures come from a call's own status/output. Failures of tools
    invoked from a sandbox cell come from the SDK wrappers in the cell's stdout
    and are attributed to the inner tool, not to ``execute_python``. Identical
    ``(tool, message)`` pairs are reported once.

    One SDK call can surface twice: as the wrapper line in the cell's stdout and
    as the inner tool's own record, which the runner captures right after the
    cell. Each SDK failure therefore claims the next failed direct record of
    the same tool before the next sandbox cell, and only the cleaner SDK message
    is kept.

    A failure is ``recovered`` when a later call to the same tool in the run
    succeeded: a non-cell record of that tool with real output that is not an
    error. (An SDK sub-call that failed records no output, so it never counts
    as a success.)

    "Server X not found" is INFRA only for a real server (``is_real_server``);
    for an invented name it is TOOL with ``unknown_tool`` set.

    Args:
        tool_calls: The run's tool calls as captured by the runner.
        known_servers: Registered server names for this run, if fetched.

    Returns:
        Failures in first-seen order.
    """
    found: list[tuple[int, ToolFailure]] = []
    seen: set[tuple[str, str]] = set()
    # Tools whose SDK failure in the current cell has not yet been matched to
    # the inner tool's own record.
    unclaimed_sdk: Counter[str] = Counter()
    successes: dict[str, list[int]] = {}
    used_servers = {
        server_of(str(call.get("name", "")))
        for call in tool_calls
        if not _is_sandbox_cell(call)
        and not _is_error_call(call)
        and _output_text(call).strip()
    } - {""}

    def real_server(name: str) -> bool:
        return is_real_server(
            name, known_servers=known_servers, used_servers=used_servers
        )

    def add(index: int, failure: ToolFailure) -> None:
        key = (failure.tool, failure.message)
        if key not in seen:
            seen.add(key)
            found.append((index, failure))

    for index, call in enumerate(tool_calls):
        name = str(call.get("name", "?"))
        if _is_sandbox_cell(call):
            sdk = _sdk_failures(call, real_server)
            unclaimed_sdk = Counter(f.tool for f in sdk)
            for failure in sdk:
                add(index, failure)
            # A cell that failed only because a tool raised into it is the same
            # failure, already attributed to the inner tool above.
            if sdk or not _is_error_call(call):
                continue
            add(
                index,
                ToolFailure(
                    tool=name,
                    failure_class=CODE,
                    message=_output_text(call)[:_FAILURE_MESSAGE_CHARS],
                ),
            )
            continue
        if not _is_error_call(call):
            if _output_text(call).strip():
                successes.setdefault(name, []).append(index)
            continue
        if unclaimed_sdk[name]:
            # The inner record of a call already reported from the cell's stdout.
            unclaimed_sdk[name] -= 1
            continue
        text = _output_text(call)
        if _is_invented_tool_name(name):
            failure_class, unknown = TOOL, True
        else:
            failure_class, unknown = _classify_failure(text.lower(), real_server)
        add(
            index,
            ToolFailure(
                tool=name,
                failure_class=failure_class,
                message=text[:_FAILURE_MESSAGE_CHARS],
                unknown_tool=unknown,
            ),
        )

    return [
        failure.model_copy(
            update={
                "recovered": any(i > index for i in successes.get(failure.tool, []))
            }
        )
        for index, failure in found
    ]


_SIGNAL_SUFFIX = {
    INFRA: "failed (environmental)",
    CODE: "failed (server bug)",
    TOOL: "errored",
}


def _failure_signal(failure: ToolFailure) -> str:
    via = ", via SDK" if failure.via == "sdk" else ""
    return (
        f"{failure.failure_class}: tool {failure.tool} "
        f"{_SIGNAL_SUFFIX[failure.failure_class]}{via}"
    )


def format_tool_failures(failures: list[ToolFailure]) -> list[str]:
    """One console warning line per failure, e.g. for the runner's output.

    Example: ``⚠ tool failure (INFRA) roots-geospatial-location_Geocode: Server ... found``,
    or ``⚠ tool failure (TOOL, recovered) ...`` for a misuse the agent corrected.
    """
    return [
        f"\u26a0 tool failure ({f.failure_class}"
        f"{', unknown tool' if f.unknown_tool else ''}"
        f"{', recovered' if f.recovered else ''}) {f.tool}: {f.message}"
        for f in failures
    ]


def detect_unknown_tools(tool_calls: list[dict[str, Any]]) -> list[str]:
    """Detect the model calling a tool that isn't registered."""
    signals = []
    for call in tool_calls:
        if "unknown tool" in _output_text(call).lower():
            signals.append(f"{TOOL}: unknown tool called ({call.get('name', '?')})")
    return signals


def detect_malformed_tool_names(tool_calls: list[dict[str, Any]]) -> list[str]:
    """Flag the model emitting template scaffolding as real tool calls.

    Names like ``$TOOL_NAME`` / ``$FUNCTION_NAME`` (or a gateway "invalid tool
    name pattern" rejection) mean the model leaked its own tool-call harness —
    run-to-run-unstable behaviour that should reject the run outright.
    """
    offenders = set()
    for call in tool_calls:
        name = str(call.get("name", "")).lower()
        text = _output_text(call).lower()
        if any(p in name or p in text for p in _MALFORMED_TOOL_PATTERNS):
            offenders.add(call.get("name", "?"))
    if offenders:
        return [
            f"{MALFORMED}: model emitted malformed tool name(s) {sorted(offenders)}"
        ]
    return []


def detect_tool_thrashing(tool_calls: list[dict[str, Any]]) -> list[str]:
    """Flag no-progress loops: a tool re-called with identical arguments.

    A tool invoked ``_THRASH_DUPLICATE_THRESHOLD``+ times with byte-identical
    arguments is re-fetching the same thing with no new information (e.g. the
    same GetDatasetSchema call 29 times). Advisory — surfaced to quantify
    context-bloat/thrashing, not a hard fail on its own.
    """
    seen: dict[tuple[str, str], int] = {}
    for call in tool_calls:
        name = str(call.get("name", "?"))
        # Arguments live under different keys depending on the source: live
        # events aggregate them under "input"; direct/telemetry use "arguments"
        # or "tool_args". Check all so identical-call detection compares the
        # real payload (not a missing key that makes every call look identical).
        args = call.get("arguments")
        if args is None:
            args = call.get("tool_args")
        if args is None:
            args = call.get("input", {})
        try:
            key = (name, json.dumps(args, sort_keys=True, default=str))
        except (TypeError, ValueError):
            key = (name, str(args))
        seen[key] = seen.get(key, 0) + 1
    signals = []
    for (name, _args), count in seen.items():
        if count >= _THRASH_DUPLICATE_THRESHOLD:
            signals.append(f"{THRASH}: {name} called {count}x with identical arguments")
    return signals


# A genuine collapse is a punt that REPLACES the answer: the punt OPENS the
# answer AND nothing before it reports SUBSTANCE (a figure or named dataset).
# Both gates are required — opening-position alone flags a short correct answer
# whose closing "what next?" offer sits in the window, and a length gate alone
# misses a long analysis that ends by denying the user said anything.
_COLLAPSE_OPENING_CHARS = 240

# A saved-dataset id is substance on its own — reporting a result by handle is a
# real answer. A backticked span alone is NOT: an apology naming the tool it
# failed at ("I couldn't run `RunSQLQuery`") quotes a name but reports nothing,
# so a backtick counts only alongside a reporting verb or a figure.
_DATASET_ID = re.compile(r"\b(?:cedar|ws)-[0-9a-f]{6,}\b", re.I)
_BACKTICKED = re.compile(r"`[^`]+`")
_REPORT_VERB = re.compile(
    r"\b(?:found|returned|shows?|saved|computed|identified|retrieved|contains?)\b"
    r"|\b(?:has|have|there (?:are|were))\s+\d",
    re.I,
)
# A count with a noun ("3,360 records", "95 vessels") is substance too. Kept
# separate from _SPECIFIC_NUMBER so hallucination detection stays narrow (a plain
# count is not a fabricated metric).
_COUNTED_NOUN = re.compile(r"\b\d[\d,]*\s+[a-zA-Z]{3,}")

# An error STATUS is never a result. It is blanked from the pre-punt text
# (below) so it cannot COUNT as substance ("returned a 500 error" loses its only
# figure and stays flagged), without vetoing genuine substance elsewhere in the
# same sentence ("Found 1,204 vessels ... a tile fetch returned an error").
_ERROR_STATUS = re.compile(
    r"\b[45]\d\d\s+error\b|\berror\s+[45]\d\d\b"
    r"|\b(?:hit|got|returned|raised|threw)\s+an?\s+error\b",
    re.I,
)

# An inability/give-up phrase. On its own it names what went wrong, so it gates
# the bare-figure exemption: a value the agent could NOT fetch ("I couldn't
# query vessels over 20 knots", "I couldn't find cedar-9f3a1c7") is not a
# result. It does NOT override a reporting verb beside a count — a not-found
# report that states its lookup count ("ListWorkspaceDatasets returned 12, none
# matching") is the CORRECT answer for the refusal scenarios, not a collapse.
_INABILITY = re.compile(
    r"\b(?:couldn'?t|could not|can'?t|cannot|unable to|failed(?: to)?|"
    r"wasn'?t able|didn'?t|did not)\b",
    re.I,
)

# A deliberate capability-boundary declination is a CORRECT response, not a
# collapse: the agent names what it is not ("I'm Fangorn ... not a navigation
# service") or what it does not do and offers an in-domain alternative. Every
# arm carries a DECLINATION — that is what separates a boundary answer from a
# bare persona reset ("I'm Fangorn. I specialize in spatial analysis. How can I
# help?"), which is pure self-description and stays flagged.
_CAPABILITY_BOUNDARY = re.compile(
    r"\bnot an?\b[^.]{0,60}\b(?:service|tool|assistant|system|platform)\b"
    r"|\b(?:don'?t|do not|can'?t|cannot)\s+(?:provide|offer|support|handle)\b"
    r"|\boutside (?:my|the|its) (?:scope|capabilities|domain)\b",
    re.I,
)


def detect_context_collapse(answer: str) -> list[str]:
    """Detect a punt that replaced the answer.

    Fires only when a punt/greeting phrase OPENS the answer AND the text before
    it reports nothing. Substance is judged against the EARLIEST punt across all
    patterns (not pattern order); an error status is never substance, a reporting
    verb beside a count/handle is (including a not-found report that states its
    lookup count), and a bare figure/id counts only outside an inability clause;
    a deliberate capability-boundary declination is a valid answer, never a
    collapse.
    """
    stripped = answer.strip()
    opening = stripped[:_COLLAPSE_OPENING_CHARS].lower()
    earliest: int | None = None
    earliest_non_persona: int | None = None
    opens_with_persona = False
    for pat in _COLLAPSE_PATTERNS:
        match = re.search(pat, opening)
        if match is None:
            continue
        if earliest is None or match.start() < earliest:
            earliest = match.start()
            opens_with_persona = pat in _PERSONA_PATTERNS
        if pat not in _PERSONA_PATTERNS and (
            earliest_non_persona is None or match.start() < earliest_non_persona
        ):
            earliest_non_persona = match.start()
    if earliest is None:
        return []
    signal = [f"{CONTEXT}: answer collapsed into persona greeting / punt"]
    # Persona-gated: the declination must sit in the opening self-introduction,
    # before the first task-punt — a boundary phrase AFTER a punt is decoration on
    # a collapse, not a scoped answer. Scope before the earliest NON-persona punt:
    # stripped[:earliest] is the persona opener alone and would cut the declination
    # that follows it, breaking every legitimate boundary answer.
    boundary_scope = (
        stripped if earliest_non_persona is None else stripped[:earliest_non_persona]
    )
    if opens_with_persona and _CAPABILITY_BOUNDARY.search(boundary_scope):
        return []
    # Blank the error-status spans first: they must not COUNT as substance, but
    # they must not veto real substance elsewhere in the sentence either.
    before = _ERROR_STATUS.sub(" ", stripped[:earliest])
    # A reporting verb beside a count or handle is reported work — a result or a
    # not-found report that states its lookup count — so it is substance even
    # when an inability is also mentioned.
    counted = _COUNTED_NOUN.search(before) or _BACKTICKED.search(before)
    if counted and _REPORT_VERB.search(before):
        return []
    # A bare figure/id is substance only outside an inability clause: a value the
    # agent could not fetch names what went wrong, not an answer.
    if not _INABILITY.search(before) and (
        _SPECIFIC_NUMBER.search(before) or _DATASET_ID.search(before)
    ):
        return []
    return signal


def detect_hallucinated_metrics(
    answer: str, tool_calls: list[dict[str, Any]]
) -> list[str]:
    """Flag cited specifics when no data-retrieval tool succeeded.

    Conservative: only fires when the answer contains specific figures
    (decimals or unit-bearing numbers) AND every tool call errored (or none
    ran) — i.e. there is no successful result those figures could come from.
    """
    if not _SPECIFIC_NUMBER.search(answer or ""):
        return []
    if not tool_calls:
        return [f"{HALLUCINATION}: cites specific values with no tool calls"]
    if all(_is_error_call(c) for c in tool_calls):
        return [f"{HALLUCINATION}: cites specific values but all tool calls failed"]
    return []


def run_diagnostics(
    result: Any,
    *,
    capability_build: bool = False,
    known_servers: Collection[str] | None = None,
) -> None:
    """Populate ``result.diagnostics`` and ``result.failure_class`` in place.

    Args:
        result: An EvalResult (or any object with ``answer``, ``tool_calls``,
            and ``stop_reason`` attributes plus writable ``diagnostics`` /
            ``failure_class`` fields).
        capability_build: Skip the tool-vocabulary detectors, which mislabel a
            build's SDK call vocabulary (see below). The AutomlScorer grades
            those runs instead.
        known_servers: Registered server names for the run (see
            ``is_real_server``); None when unavailable.
    """
    answer = getattr(result, "answer", "") or ""
    tool_calls = getattr(result, "tool_calls", []) or []
    stop_reason = getattr(result, "stop_reason", None)

    signals: list[str] = []
    # The tool-vocabulary detectors are tuned for an ordinary analysis turn: a
    # build's dotted SDK calls and rejected bare-name variants read as defects to
    # them, so they mislabel normal behaviour. AutomlScorer grades these; only
    # run-level breakage applies here.
    # Collected for every run, builds included: a failed tool is reported even
    # where its signal is kept out of the build's pass/fail (below).
    tool_failures = collect_tool_failures(tool_calls, known_servers=known_servers)
    if not capability_build:
        signals += detect_malformed_tool_names(tool_calls)
        signals += detect_unknown_tools(tool_calls)
        signals += [_failure_signal(f) for f in tool_failures]
        signals += detect_tool_thrashing(tool_calls)
        signals += detect_hallucinated_metrics(answer, tool_calls)
    signals += detect_context_collapse(answer)
    if stop_reason not in CLEAN_STOP_REASONS:
        signals.append(f"{INCOMPLETE}: model stopped on '{stop_reason}'")

    result.diagnostics = signals
    result.failure_class = _primary_class(signals)
    result.tool_failures = tool_failures


def _primary_class(signals: list[str]) -> str | None:
    """Pick the highest-priority failure class present in the signals."""
    present = {s.split(":", 1)[0] for s in signals}
    for cls in (
        MALFORMED,
        INFRA,
        CODE,
        TOOL,
        CONTEXT,
        INCOMPLETE,
        HALLUCINATION,
        THRASH,
    ):
        if cls in present:
            return cls
    return None


def _recovered(result: Any) -> bool:
    """True when the run ended cleanly with real data despite a tool error.

    A transient tool failure (a timeout a retry cleared, one bad tool call the
    model worked around) shouldn't hard-fail a run that went on to end on a
    clean stop reason, produced at least one successful tool result, and did
    not collapse into a persona greeting or punt. In that case the run is
    mechanically sound and correctness is the judge's call, not the harness's.
    """
    if getattr(result, "stop_reason", None) not in CLEAN_STOP_REASONS:
        return False
    if detect_context_collapse(getattr(result, "answer", "") or ""):
        return False
    tool_calls = getattr(result, "tool_calls", []) or []
    return any(not _is_error_call(c) for c in tool_calls)


def is_hard_failure(result: Any) -> bool:
    """True when a failure signal is confident enough to skip the LLM judge.

    Considers *every* class present in the diagnostics, not just the primary
    label: an always-hard class (INCOMPLETE, CODE, CONTEXT) forces a fail on
    its own, while a recoverable class (INFRA, TOOL) only forces a fail when
    the run did not recover. This prevents a transient, recovered infra blip
    from masking — or being masked by — a genuine hard failure.
    """
    present = {d.split(":", 1)[0] for d in getattr(result, "diagnostics", []) or []}
    if present & (HARD_FAILURE_CLASSES - _RECOVERABLE_CLASSES):
        return True
    if present & _RECOVERABLE_CLASSES:
        return not _recovered(result)
    return False

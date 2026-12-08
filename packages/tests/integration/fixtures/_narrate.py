"""Human-readable narration for flow tests.

Flow tests are most useful when reading the captured output tells you
the story of what happened, not just whether it passed. These helpers
print structured plain-text blocks at three points:

  - describe_flow(): the upfront banner with the test's intent and
    the user-message sequence it will exercise.
  - turn(): one block per agent turn — what the user said, the
    agent's response, the tool calls it made.
  - judge_pass() / judge_fail(): one line per assert_llm verdict.

Output is plain ASCII (no emojis), uses `===` and `---` separators
for visual grouping, and truncates long fields. To see the narration
during a green test run pass `-s` to pytest (otherwise pytest only
shows captured output for failures).
"""

from __future__ import annotations

from typing import Any

_BANNER = "=" * 72
_RULE = "-" * 72
_TRUNC = 600


def describe_flow(name: str, *steps: str) -> None:
    """Print an upfront banner naming the flow and its user-message sequence."""
    print()
    print(_BANNER)
    print(f"FLOW: {name}")
    if steps:
        print(_RULE)
        print("Sequence:")
        for i, step in enumerate(steps, 1):
            print(f"  {i}. {_truncate(step, 200)}")
    print(_BANNER)


def turn(
    index: int,
    user_message: str,
    assistant_text: str,
    tool_calls: list[dict[str, Any]] | None,
    stop_reason: str | None,
    execution_id: str | None = None,
    trace_id: str | None = None,
) -> None:
    """Print one block describing a single conversation turn.

    Each tool call prints its input AND the result it returned, plus the
    execution id and trace id. CI runs without ``-s``, so this narration is
    only surfaced when a test FAILS (pytest dumps captured stdout) — which is
    exactly when you need to see what query the agent ran, what rows came
    back, and where to find the full trace. The agent's spans are exported by
    the in-cluster services; the trace id is the handle to look the trace up
    in Tempo/Grafana. For transient, data-dependent failures this transcript
    is the diagnosis.
    """
    print()
    print(f"--- Turn {index} {_RULE[len(f'--- Turn {index} ') :]}")
    if execution_id or trace_id:
        print(f"EXEC: {execution_id or '?'}  TRACE: {trace_id or '?'}")
    print(f"USER: {_truncate(user_message, 300)}")
    print(f"AGENT: {_truncate(assistant_text or '(empty)', _TRUNC)}")
    if tool_calls:
        print(f"TOOLS: {len(tool_calls)} calls")
        for i, call in enumerate(tool_calls[:10], 1):
            name = call.get("name", "?")
            print(f"  [{i}] {name}")
            if "input" in call:
                print(f"      input:  {_truncate_value(call.get('input'), 800)}")
            # Only call carries a result key once paired with its return.
            if "result" in call:
                print(f"      result: {_truncate_value(call.get('result'), 800)}")
    else:
        print("TOOLS: (none)")
    print(f"STOP: {stop_reason or '(unknown)'}")


def judge_pass(claim: str) -> None:
    """One-line confirmation that the judge passed a claim."""
    print(f"  [PASS] {_truncate(claim, 240)}")


def judge_fail(claim: str, reasoning: str) -> None:
    """Two-line failure block with the judge's reasoning.

    Called *before* assert_llm raises so the failure narrative shows
    in pytest's captured output even when the test stops here.
    """
    print(f"  [FAIL] {_truncate(claim, 240)}")
    print(f"         reason: {_truncate(reasoning, 400)}")


def _truncate(text: str, limit: int) -> str:
    text = text.replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _truncate_value(value: Any, limit: int) -> str:
    """Stringify any tool input/result (dict, list, str) and truncate it."""
    if value is None:
        return "(none)"
    text = value if isinstance(value, str) else str(value)
    return _truncate(text, limit)

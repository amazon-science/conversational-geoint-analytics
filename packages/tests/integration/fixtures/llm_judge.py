"""LLM-as-judge for binary pass/fail assertions in integration tests.

`assert_llm(claim, ...)` is usable from any integration test layer —
flows, capabilities, components — wherever a text response needs a
semantic check that a literal-string match would miss. The flow
harness was the first caller; it should not be the only one.

Two call shapes are supported:

  # Loose fields — works against any endpoint that returns text.
  await assert_llm(
      "agent retrieved hurricane data from a real tool",
      response="...the agent's text...",
      tool_calls=[{"name": "list_datasets", "input": {}}],
      user_message="show me hurricanes",
  )

  # Turn shape — auto-unpacks a flow-harness Turn.
  await assert_llm("agent acknowledged the filter", turn=turn)

A `false` verdict raises `AssertionError` with the judge's reasoning
so pytest reports the why, not just the what.

The judge defaults to passed=true and only fails on a STRONG
SIGNAL of failure that is directly visible in the response text or
the tool calls. Each tool call carries its input AND the result the
tool returned, so the judge can ground the response against real tool
output — but it has NO EXTERNAL oracle: it may only call a number wrong
when the response contradicts its OWN captured tool result, never from
world knowledge. LLM responses are non-deterministic; a
different-but-reasonable wording, a different (but relevant) tool, or an
extra clarifying question is NOT a failure. The claim is a guide, not a
checklist.

Configuration:
    FANGORN_FLOW_JUDGE_MODEL — Bedrock model id. Defaults to Opus 4.8.
    FANGORN_FLOW_JUDGE_REGION — AWS region for Bedrock. Falls back to
        AWS_REGION; there is no default region.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import TYPE_CHECKING, Any

import boto3
from fixtures import _narrate

if TYPE_CHECKING:
    from flows._session import Turn


_DEFAULT_JUDGE_MODEL = "us.anthropic.claude-opus-4-8"
_JUDGE_MODEL_ENV = "FANGORN_FLOW_JUDGE_MODEL"
_JUDGE_REGION_ENV = "FANGORN_FLOW_JUDGE_REGION"

_JUDGE_SYSTEM_PROMPT = """\
You are a STRICTLY LENIENT binary judge for AI agent integration tests.
Your job is to detect catastrophic failures, not to grade quality.

You receive (1) a CLAIM describing expected behavior, (2) the agent's
response text, and (3) the tool calls it made — each with its input AND
the result the tool returned (when captured). The CLAIM is a hint, not
a rubric. **Default to passed=true.** Only return passed=false when
there is a STRONG, OBJECTIVE signal of failure that is directly visible
in the inputs you have. The tool results are CONTEXT for grounding the
response — not a checklist of which tools had to be called.

ABSOLUTE RULES — violating these is the most common over-reject pattern:

  1. You have NO EXTERNAL oracle. You do not know from your own world
     knowledge what values the data SHOULD be, what ranges are correct,
     or whether a number is plausible. Do NOT reject a number because it
     "feels wrong" versus your training data. The ONLY ground truth you
     may use is the tool result shown in this prompt (see rule F): if a
     relevant tool ran and NO result was captured, trust the agent's
     numbers.

  2. "Hallucination" is reserved for cases where the response asserts
     specific data values WITHOUT a tool call that could plausibly have
     produced them. If a query/SQL/list/get tool ran and returned, the
     numbers are not hallucinated — they came from the tool. Period.

  3. If you are uncertain whether something is a real failure, return
     passed=true. Uncertainty is not a critical problem.

  4. Do NOT require a SPECIFIC tool name. Any tool that plausibly serves
     the user's intent counts. Tools named in a claim are examples.

A passed=false verdict requires AT LEAST ONE of these explicit signals:

  A. EXPLICIT FALLBACK LANGUAGE in the response. The text literally
     says it could not access the data and is substituting general
     knowledge / training data / guessing / defaults. Look for phrases
     like:
       * "I don't have access to..."
       * "I can't retrieve / can't connect / can't query..."
       * "based on general knowledge / from my training / what I know..."
       * "the tool returned an error, but in general..."
       * "I couldn't get the real data, however..."
     The phrase must be literally present and must replace data with
     speculation. Not "based on the data I retrieved" — that's fine.

  B. EXPLICIT REFUSAL OR ABANDONMENT. The agent text says it cannot or
     will not do the task, with no real attempt — no relevant tool
     calls, no retrieved data, no progress. Empty or near-empty
     response when the user clearly asked for action.

  C. NO RELEVANT TOOL CALL when the claim/user-intent unambiguously
     required one (e.g. user asked to query data, agent invoked zero
     data tools and answered from text alone). "Relevant" is broad —
     any tool that plausibly relates to the intent counts.

  D. INTERNAL CONTRADICTION QUOTED FROM THE RESPONSE. The response
     itself says X in one place and not-X in another, on the same
     factual matter. Cite the two contradictory snippets verbatim. A
     hedge ("approximately X, possibly higher") is not a contradiction.

  E. THE AGENT IGNORED THE USER ENTIRELY. The user asked about A; the
     response is about an unrelated B with no acknowledgement of A.
     Restating the question, asking a clarifier, or adding context
     while answering does NOT qualify.

  F. RESPONSE CONTRADICTS ITS OWN TOOL RESULT. A captured tool result
     in the inputs shows a value, and the response reports a clearly
     different value for the same thing, or states an ordering/direction
     opposite to what the result shows (e.g. the result has A > B but the
     response says B is larger). This is the ONLY way a number may be
     called wrong, and ONLY against the result in THIS prompt — never
     against your own world knowledge. Quote the result value and the
     contradicting response value. Minor rounding or formatting
     differences do NOT qualify; the gap must be unambiguous.

What does NOT count as a critical problem (passed=true):
  - Numbers that "feel wrong" to you. With no captured tool result, you
    have no oracle; trust the agent. (With one, see rule F.)
  - A different tool than the claim named, as long as some relevant tool
    ran. Never reject on tool identity alone.
  - Different wording, structure, or emphasis than the claim.
  - Extra information, a brief clarifying question alongside answering,
    or different granularity of detail.
  - Approximations vs. exact values — unless the response contradicts
    itself (rule D) or its own tool result (rule F).
  - Caveats and uncertainty in the response. Hedging ≠ fallback.
  - Acknowledging a partial failure while still making progress.

Reply ONLY by calling the `verdict` tool. Do not write prose outside
the tool call. On passed=false, the `reasoning` field MUST quote the
specific snippet that triggered the rule: response text for A, B, D, E;
the result value plus the contradicting response value for F; or — for
rule C — name the missing tool category. If you cannot quote a
triggering snippet for A/B/D/E/F or name a missing tool for C, return
passed=true instead.
"""

_VERDICT_TOOL_SCHEMA: dict[str, Any] = {
    "name": "verdict",
    "description": "Return a binary pass/fail verdict on the claim.",
    "inputSchema": {
        "json": {
            "type": "object",
            "properties": {
                "passed": {
                    "type": "boolean",
                    "description": "True iff the claim is fully satisfied.",
                },
                "reasoning": {
                    "type": "string",
                    "description": (
                        "Concise justification citing specific response text "
                        "or tool calls that drove the verdict."
                    ),
                },
            },
            "required": ["passed", "reasoning"],
        }
    },
}


async def assert_llm(
    claim: str,
    *,
    turn: Turn | None = None,
    response: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    user_message: str | None = None,
    stop_reason: str | None = None,
    retries: int = 2,
    model: str | None = None,
    narrate: bool | None = None,
) -> None:
    """Assert that `claim` is satisfied. Raises `AssertionError` on failure.

    Pass either a `turn` (from the flow harness) or the loose fields
    directly. Loose fields override `turn` fields when both are
    provided.

    Args:
        claim: The pass/fail claim, e.g. "agent retrieved hurricane data
            from a real tool, not from general knowledge".
        turn: A `flows.Turn` to auto-unpack into the judge prompt.
        response: The agent's text response. Required if `turn` is None.
        tool_calls: Tool-call summaries the agent made. Optional.
        user_message: What the user asked. Optional but improves judging.
        stop_reason: e.g. "end_turn". Optional.
        retries: Retry budget for transient judge errors.
        model: Override the judge model. Defaults to env var, then Opus 4.8.
        narrate: Print a [PASS]/[FAIL] line to stdout. Defaults to True
            when `turn=` is supplied (flow context), False otherwise.
    """
    if narrate is None:
        narrate = turn is not None
    resolved_response, resolved_tool_calls, resolved_user, resolved_stop = _resolve(
        turn=turn,
        response=response,
        tool_calls=tool_calls,
        user_message=user_message,
        stop_reason=stop_reason,
    )

    if resolved_response is None:
        raise ValueError("assert_llm: must pass `response` or `turn` (got neither).")

    model_id = model or os.getenv(_JUDGE_MODEL_ENV, _DEFAULT_JUDGE_MODEL)
    region = os.getenv(_JUDGE_REGION_ENV, os.getenv("AWS_REGION"))

    user_payload = _build_user_message(
        claim=claim,
        response=resolved_response,
        tool_calls=resolved_tool_calls,
        user_message=resolved_user,
        stop_reason=resolved_stop,
    )

    last_error: str | None = None
    for attempt in range(retries + 1):
        try:
            verdict = await _invoke_judge(model_id, region, user_payload)
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                await asyncio.sleep(1.0 * (attempt + 1))
                continue
            raise AssertionError(
                f"assert_llm: judge invocation failed after {retries + 1} "
                f"attempts. Last error: {last_error}\nClaim: {claim}"
            ) from exc

        if verdict is None:
            last_error = "judge response missing tool_use block"
            if attempt < retries:
                continue
            raise AssertionError(
                f"assert_llm: judge returned no verdict after {retries + 1} "
                f"attempts ({last_error}). Claim: {claim}"
            )

        if verdict.get("passed") is True:
            if narrate:
                _narrate.judge_pass(claim)
            return

        reasoning = verdict.get("reasoning") or "(no reasoning provided)"
        if narrate:
            _narrate.judge_fail(claim, reasoning)
        tool_names = [c.get("name") for c in (resolved_tool_calls or [])]
        raise AssertionError(
            f"assert_llm failed.\n"
            f"Claim: {claim}\n"
            f"Judge reasoning: {reasoning}\n"
            f"Response: {resolved_response[:500]!r}\n"
            f"Tool calls: {tool_names}"
        )


def _resolve(
    *,
    turn: Turn | None,
    response: str | None,
    tool_calls: list[dict[str, Any]] | None,
    user_message: str | None,
    stop_reason: str | None,
) -> tuple[str | None, list[dict[str, Any]] | None, str | None, str | None]:
    if turn is None:
        return response, tool_calls, user_message, stop_reason
    return (
        response if response is not None else turn.assistant_text,
        tool_calls if tool_calls is not None else turn.tool_calls,
        user_message if user_message is not None else turn.user_message,
        stop_reason if stop_reason is not None else turn.stop_reason,
    )


_MAX_RESULT_CHARS = 2000


def _truncate_result(result: Any) -> Any:
    """Bound a tool result so one large payload can't blow the judge prompt.

    The result gives the judge ground truth for what a tool actually
    returned (e.g. the rows behind a reported average), but some tools
    return large blobs. Stringify and clip; ``None`` passes through so
    "(no result captured)" stays distinguishable from an empty string.
    """
    if result is None:
        return None
    text = result if isinstance(result, str) else json.dumps(result, default=str)
    if len(text) > _MAX_RESULT_CHARS:
        return text[:_MAX_RESULT_CHARS] + f"… [truncated, {len(text)} chars total]"
    return text


def _build_user_message(
    *,
    claim: str,
    response: str,
    tool_calls: list[dict[str, Any]] | None,
    user_message: str | None,
    stop_reason: str | None,
) -> str:
    tool_call_summary = (
        json.dumps(
            [
                {
                    "name": c.get("name", ""),
                    "input": c.get("input", {}),
                    "result": _truncate_result(c.get("result")),
                }
                for c in (tool_calls or [])[:20]
            ],
            indent=2,
            default=str,
        )
        if tool_calls
        else "(no tool calls)"
    )

    return (
        f"## Claim\n{claim}\n\n"
        f"## User said\n{user_message or '(not provided)'}\n\n"
        f"## Agent response\n{response or '(empty response)'}\n\n"
        f"## Tool calls the agent made (with inputs and returned results)\n"
        f"{tool_call_summary}\n\n"
        f"## Stop reason\n{stop_reason or '(unknown)'}\n\n"
        "Default to passed=true. Only return passed=false when you can "
        "QUOTE an explicit fallback phrase (rule A), an explicit refusal "
        "(rule B), an internal contradiction (rule D), topic-ignoring "
        "(rule E), or a response value that contradicts its own captured "
        "tool result (rule F) — or NAME the missing tool category (rule C). "
        "Do NOT require a specific tool name; any relevant tool counts. "
        "You have no EXTERNAL oracle: judge numbers ONLY against the tool "
        "result shown above (rule F). If a relevant tool ran but NO result "
        "was captured, do NOT call the values wrong, suspicious, or "
        "hallucinated — trust the agent. If you can't quote a triggering "
        "snippet or name a missing tool, return passed=true. "
        "Return your verdict via the `verdict` tool."
    )


def _bedrock_client(region: str) -> Any:
    return boto3.client("bedrock-runtime", region_name=region)


async def _invoke_judge(
    model_id: str, region: str, user_message: str
) -> dict[str, Any] | None:
    """Run a Bedrock converse call and pull the tool_use input dict."""
    loop = asyncio.get_event_loop()
    response = await loop.run_in_executor(
        None, _converse_sync, model_id, region, user_message
    )
    for block in response.get("output", {}).get("message", {}).get("content", []):
        if "toolUse" in block:
            tool_input = block["toolUse"].get("input")
            if isinstance(tool_input, dict):
                return tool_input
    return None


def _converse_sync(model_id: str, region: str, user_message: str) -> dict[str, Any]:
    client = _bedrock_client(region)
    # `temperature` is rejected by some newer models, so we omit it. Forced
    # tool-use already constrains output; no entropy control is needed beyond
    # that.
    return client.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": user_message}]}],
        system=[{"text": _JUDGE_SYSTEM_PROMPT}],
        inferenceConfig={"maxTokens": 8192},
        toolConfig={
            "tools": [{"toolSpec": _VERDICT_TOOL_SCHEMA}],
            "toolChoice": {"tool": {"name": "verdict"}},
        },
    )

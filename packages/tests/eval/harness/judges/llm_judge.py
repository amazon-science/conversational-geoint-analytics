"""LLM-as-judge using Bedrock for quality scoring.

Adapted from packages/tests/eval/graft/judge.py with generalized
scoring dimensions for agent evaluation.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3

from packages.tests.eval.harness.config import resolve_model_id
from packages.tests.eval.harness.results.models import EvalResult, JudgeScore
from packages.tests.eval.harness.scenarios.models import EvalScenario
from packages.tests.eval.harness.token_usage import ROLE_JUDGE, rollup_from_usage

JUDGE_SYSTEM_PROMPT = """\
You are an expert evaluator for AI agent responses in geospatial intelligence analysis.

HOW THIS AGENT WORKS (read carefully — do not penalize the execution model):
This is a CODE-NATIVE agent. Its PRIMARY tool is `execute_python`, a persistent
notebook. It does NOT call MCP tools as separate top-level tool calls — it calls
them from INSIDE `execute_python` via a pre-imported SDK (e.g. `analytics.sql(...)`,
`ds.head(...)`, `data.query(...)`). So in the tool-call trace you will see
`execute_python` interleaved with the MCP tools it invoked (RunSQLQuery,
GetDatasetSchema, CreateArtifact, …). This is the CORRECT, intended pattern —
NOT "using a non-standard tool" and NOT redundancy.

Therefore:
- An "Expected Tool" counts as USED if it appears in the trace at all, even when
  it was invoked through `execute_python`. Do NOT dock completeness/tool_selection
  for the agent "using execute_python instead of" an expected tool — execute_python
  is how it reaches that tool.
- `analytics.sql(...)` returns the RESULT ROWS as a DataFrame in ONE call (one
  `RunSQLQuery` — the rows come back inline, no separate read-back). Sampling a
  raw dataset is just a query too: `ds.head(n)` is `SELECT * LIMIT n` →
  `RunSQLQuery`. So a "show me a sample / inspect" task reaching for RunSQLQuery
  (not a separate preview tool) is CORRECT, not a wrong tool choice.
- A few `execute_python` cells to orient (schema, a small sample), then compute,
  then answer is normal, efficient code-native work — not tool sprawl.
- Judge EFFICIENCY on genuine waste (re-running the SAME query many times,
  OFFSET-pagination loops, dozens of redundant cells), NOT on the presence of
  execute_python alongside SDK-invoked MCP tools.

Score the agent's response on these dimensions (1-5 each):

1. **completeness** — Did the agent fully answer the query? (Expected tools reached
   via execute_python count as used.)
2. **correctness** — Is the answer factually accurate? Are the computations/queries right?
3. **efficiency** — Genuine waste only (repeated identical queries, pagination
   loops, many redundant cells). The normal execute_python→SDK pattern, and
   sql() returning its rows in one RunSQLQuery call, are NOT waste.
4. **tool_selection** — Were the right capabilities used for the task? (Reached via
   the SDK inside execute_python is correct — that is the platform's model.)
5. **answer_quality** — Is the final answer clear, well-structured, and useful to an analyst?

Scoring guide:
- 5: Excellent, optimal
- 4: Good, minor issues
- 3: Acceptable, some gaps
- 2: Poor, significant issues
- 1: Failed, major problems

Respond ONLY with a JSON object:
{
    "completeness": <1-5>,
    "correctness": <1-5>,
    "efficiency": <1-5>,
    "tool_selection": <1-5>,
    "answer_quality": <1-5>,
    "overall": <1-5>,
    "reasoning": "<brief explanation>"
}
"""

JUDGE_USER_TEMPLATE = """\
## Query
{query}

## Expected Tools
{expected_tools}

## Expected Keywords in Answer
{expected_keywords}

## Agent Tool Calls
{tool_calls}

## Agent Answer
{answer}

## Errors
{errors}

Score this response.
"""


def _extract_json_object(text: str) -> str:
    """Pull the judge's JSON object out of whatever prose it wrapped it in.

    The judge is *asked* for bare JSON, but a chat model will sometimes lead with
    "Here is my evaluation:" or trail with "Hope this helps." The previous logic
    only stripped code fences when the response STARTED with one, so any preamble
    fell through to ``json.loads`` on the raw text and raised — and the ``except``
    turned that into ``overall=0.0``, i.e. a scenario the agent handled CORRECTLY
    was recorded as a hard FAIL.

    That failure mode is worse than a crash: it is indistinguishable from a real
    regression in the results, so it quietly drags the pass rate and sends you
    hunting a product bug that does not exist. Verified against the three
    scripts_adversarial scenarios it mis-scored (their DB state proved the agent
    did the right thing).

    Strategy: prefer a fenced block, else take the outermost ``{...}`` span.
    Returns the input unchanged when neither is present, so the caller still
    raises a JSONDecodeError for a genuinely unparsable response rather than
    silently scoring it.
    """
    stripped = text.strip()
    if "```" in stripped:
        # Content between the first fence's newline and the next fence.
        after = stripped.split("```", 1)[1]
        if "\n" in after:
            after = after.split("\n", 1)[1]
        candidate = after.split("```", 1)[0].strip()
        if candidate:
            return candidate
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


def _format_tool_calls_for_judge(tool_calls: list[dict[str, Any]] | None) -> str:
    """Render tool calls for the judge WITHOUT hiding the ones that matter.

    A naive ``tool_calls[:20]`` drops everything after the 20th call — but on a
    long multi-step run the decisive tools (e.g. SaveScript/ScheduleScript) land
    LAST, so truncating the head made the judge conclude "never called" and fail
    a run that actually succeeded. Instead: always give the judge the full,
    ordered list of tool NAMES (cheap, and this is what completeness/tool-selection
    turn on), plus full argument/result detail for the first and last few calls
    for context. No decisive call is ever invisible.
    """
    if not tool_calls:
        return "none"
    names = [tc.get("name", "?") for tc in tool_calls]
    parts = [f"All {len(tool_calls)} tool calls in order:", json.dumps(names)]
    detail_head, detail_tail = 8, 8
    if len(tool_calls) <= detail_head + detail_tail:
        parts.append("\nFull detail:")
        parts.append(json.dumps(tool_calls, indent=2, default=str))
    else:
        parts.append(f"\nFirst {detail_head} (detail):")
        parts.append(json.dumps(tool_calls[:detail_head], indent=2, default=str))
        parts.append(f"\nLast {detail_tail} (detail):")
        parts.append(json.dumps(tool_calls[-detail_tail:], indent=2, default=str))
    return "\n".join(parts)


def _format_answer_for_judge(answer: str | None, budget: int = 6000) -> str:
    """Show the judge both ENDS of a long answer.

    The final answer's conclusion (what was built/saved/scheduled) is at the END,
    but ``answer[:2000]`` kept only the opening — so the judge never saw the
    result on long runs. Keep the head and the tail (the tail carries the
    outcome), eliding the middle.
    """
    if not answer:
        return "(no answer)"
    if len(answer) <= budget:
        return answer
    head = budget // 2
    tail = budget - head
    return f"{answer[:head]}\n\n...[middle elided]...\n\n{answer[-tail:]}"


def _render_query_for_judge(scenario: EvalScenario) -> str:
    """Render the user request the judge scores against.

    For a multi-turn scenario the deliverable is judged against the WHOLE
    conversation. Feeding only ``scenario.query`` (turn 1) made the judge score
    the final answer against a stale request — e.g. it penalized a run for
    "changing the cutoff to 4 PM without being asked" when turn 2 explicitly
    asked for exactly that. Render every turn so the judge sees what the user
    actually requested by the end.
    """
    if scenario.turns:
        return "\n".join(f"[Turn {i + 1}] {t}" for i, t in enumerate(scenario.turns))
    return scenario.query


class LLMJudge:
    """Bedrock-powered LLM-as-judge for eval scoring."""

    def __init__(
        self,
        model_id: str = "us.anthropic.claude-sonnet-4-6",
        region: str | None = None,
    ) -> None:
        self._model_name, self._model_id = resolve_model_id(model_id)
        self._region = region or os.environ.get("AWS_REGION")
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = boto3.client("bedrock-runtime", region_name=self._region)
        return self._client

    async def score(self, scenario: EvalScenario, result: EvalResult) -> JudgeScore:
        """Score a result using LLM-as-judge."""
        import asyncio

        # Build the user message
        user_message = JUDGE_USER_TEMPLATE.format(
            query=_render_query_for_judge(scenario),
            expected_tools=", ".join(scenario.expected_tools) or "none specified",
            expected_keywords=", ".join(scenario.expected_output_keywords) or "none",
            tool_calls=_format_tool_calls_for_judge(result.tool_calls),
            answer=_format_answer_for_judge(result.answer),
            errors=", ".join(result.errors) if result.errors else "none",
        )

        # Call Bedrock (sync in async wrapper)
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(None, self._invoke_bedrock, user_message)

        return self._parse_response(response)

    def _invoke_bedrock(self, user_message: str) -> dict[str, Any]:
        """Synchronous Bedrock converse call."""
        client = self._get_client()
        response = client.converse(
            modelId=self._model_id,
            messages=[
                {"role": "user", "content": [{"text": user_message}]},
            ],
            system=[{"text": JUDGE_SYSTEM_PROMPT}],
            # No temperature — newer models (Sonnet 5.5) reject the field.
            inferenceConfig={"maxTokens": 1024},
        )
        return response

    def _parse_response(self, response: dict[str, Any]) -> JudgeScore:
        """Parse Bedrock response into JudgeScore."""
        usage_rollups = rollup_from_usage(
            role=ROLE_JUDGE,
            model_name=self._model_name,
            model_id=self._model_id,
            usage=response.get("usage", {}),
        )
        try:
            output = response["output"]["message"]["content"][0]["text"]
            data = json.loads(_extract_json_object(output))

            dimensions = {
                k: float(v)
                for k, v in data.items()
                if k
                in (
                    "completeness",
                    "correctness",
                    "efficiency",
                    "tool_selection",
                    "answer_quality",
                )
            }

            overall = float(data.get("overall", 0))
            if overall == 0 and dimensions:
                overall = sum(dimensions.values()) / len(dimensions)

            return JudgeScore(
                judge_name="llm_judge",
                dimensions=dimensions,
                overall=overall,
                reasoning=data.get("reasoning", ""),
                passed=overall >= 3.0,
                usage_rollups=usage_rollups,
            )
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            return JudgeScore(
                judge_name="llm_judge",
                overall=0.0,
                reasoning=f"Failed to parse judge response: {e}",
                passed=False,
                usage_rollups=usage_rollups,
            )

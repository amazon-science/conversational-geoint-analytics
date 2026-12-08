"""Integration test for on-demand tool discovery (code-native chat).

The chat agent is code-native: it boots with a tiny native tool surface
(``execute_python`` + effect tools) and reaches the long tail of MCP tools at
runtime from *inside* ``execute_python`` via the SDK — it introspects
``data.sources`` (``dir(data.sources)``) to find a source, then invokes it as a
live object (or via ``tools.call``). This is the successor to the old
``discover_tools`` meta-tool: same goal (no context-window overflow from
hundreds of tool schemas), reached code-natively.

These tests validate that:
1. The agent discovers + invokes an external ESRI tool on demand, and the
   nested MCP call surfaces on the terminal event's ``metadata.call_log``.
2. The agent's native tool surface stays tiny — hundreds of external tool
   schemas are NOT mounted as native tools at boot.

Uses ESRI servers as the external data source since they are always
configured and don't require per-environment API keys.

Run with:
    uv run pytest packages/tests/integration/components/entmoot/test_tool_discovery.py -v
"""

import json
import os
import re

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.llm,
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]


def _collect_sse_events(lines: list[str]) -> list[dict]:
    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


def _nested_call_log(events: list[dict]) -> list[dict]:
    """The nested MCP calls a code-native turn made, from the terminal event."""
    for event in events:
        if event.get("type") == "response_end":
            return [
                c
                for c in ((event.get("metadata") or {}).get("call_log") or [])
                if isinstance(c, dict)
            ]
    return []


def _dataset_id_from_record(rec: dict) -> str | None:
    """Pull a persisted-dataset id out of a call-log record's result.

    The executor's ``_attach_call_log`` json.dumps-stringifies every result
    (and trims it to a char cap), so the result reaching a test is a STRING,
    not a dict — a naive ``result.get("id")`` always misses. Parse the string:
    a clean ``json.loads`` when it wasn't truncated, else a regex for the ``id``
    field (which appears early in a WorkspaceRef, so it survives the trim).
    """
    raw = rec.get("result")
    if not isinstance(raw, str):
        # Defensive: if a future change stops stringifying, still handle a dict.
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            return raw["id"]
        return None
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict) and isinstance(obj.get("id"), str):
            return obj["id"]
    except json.JSONDecodeError:
        pass
    match = re.search(r'"id"\s*:\s*"([^"]+)"', raw)
    return match.group(1) if match else None


class TestToolDiscovery:
    """On-demand (runtime) tool discovery in the code-native ChatExecutor."""

    @pytest.mark.timeout(240)
    async def test_chat_discovers_and_uses_esri_tools(
        self,
        require_roots_geospatial_esri_1: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Chat discovers an ESRI tool at runtime and invokes it.

        Validates the code-native discovery flow end to end:
        1. Agent boots with only the native ``execute_python`` surface.
        2. Inside ``execute_python`` it introspects ``data.sources`` to find an
           ESRI source, then invokes it (as a live object or via ``tools.call``).
        3. The nested ESRI call surfaces on ``metadata.call_log`` — proving the
           tool was discovered and actually executed, not hallucinated.
        """
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "Find and fetch data from an ESRI feature service "
                                "on roots-geospatial-esri-1 (e.g. active hurricanes, wildfires, "
                                "or seismic data). Search the tool catalog to "
                                "discover the right tool, then call it and tell me "
                                "what you got back."
                            ),
                        }
                    ],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 202, (
            f"Expected 202, got {response.status_code}: {response.text}"
        )
        execution_id = response.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=180.0,
        ) as stream:
            async for line in stream.aiter_lines():
                lines.append(line)

        events = _collect_sse_events(lines)
        call_log = _nested_call_log(events)

        # The prompt asks the agent to fetch+persist ESRI data into the SHARED
        # analyst workspace. Capture any dataset ids created by roots-geospatial-esri-1
        # calls so they can be cleaned up — otherwise each run leaks a dataset
        # into shared state. The id lives in the (stringified) call-log result,
        # so parse it rather than indexing a dict (see _dataset_id_from_record).
        created_dataset_ids = {
            ds_id
            for c in call_log
            if "roots-geospatial-esri-1" in (c.get("tool_name") or "")
            and not c.get("is_error")
            for ds_id in [_dataset_id_from_record(c)]
            if ds_id
        }

        try:
            assert len(events) > 0, "No SSE events received"

            event_types = [e.get("type") for e in events]
            assert "response_end" in event_types, (
                f"No response_end — execution may have timed out. Types: {event_types}"
            )

            end_event = next(e for e in events if e.get("type") == "response_end")
            assert end_event.get("status") != "error", (
                f"Execution failed: {end_event.get('metadata', {}).get('error')}"
            )

            # Runtime discovery happens inside execute_python: the agent
            # introspects ``data.sources`` in the sandbox. That discovery is
            # visible in the execute_python code the agent ran (not a native
            # tool call).
            exec_code = " ".join(
                str((e.get("tool_args") or {}).get("code", "")).lower()
                for e in events
                if e.get("type") == "tool_call"
            )
            assert "data.sources" in exec_code, (
                f"Agent never introspected data.sources to discover a tool. "
                f"execute_python code: {exec_code[:400]}"
            )

            # The discovered ESRI tool must have actually executed — its nested
            # MCP call surfaces on the call log with an roots-geospatial-esri-1 name.
            esri_calls = [
                c
                for c in call_log
                if "roots-geospatial-esri-1" in (c.get("tool_name") or "")
            ]
            assert esri_calls, (
                f"No roots-geospatial-esri-1 tool ran. call_log tool_names="
                f"{[c.get('tool_name') for c in call_log]}"
            )
            assert any(not c.get("is_error") for c in esri_calls), (
                f"Every roots-geospatial-esri-1 call errored: "
                f"{[c.get('result') for c in esri_calls][:1]}"
            )

            # Guard the cleanup: a successful ESRI fetch persists a dataset, so
            # we MUST have captured an id to delete in the finally. If this
            # trips, the id-extraction regressed and the delete loop would
            # silently no-op — re-leaking into the shared workspace.
            assert created_dataset_ids, (
                "Expected to capture an ESRI dataset id for cleanup, but got "
                "none — id extraction from the call-log result regressed, so "
                "the finally would leak the dataset into the shared workspace."
            )
        finally:
            # Clean up any dataset the turn persisted into the shared workspace.
            for dataset_id in created_dataset_ids:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )

    @pytest.mark.timeout(240)
    async def test_chat_boots_with_tiny_native_tool_surface(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Chat does NOT mount hundreds of external tool schemas as native tools.

        The context-overflow fix: the agent's native Strands tool surface is
        deliberately tiny (``execute_python``, ``spawn``, ``skills``, and the
        effect tools). Every external MCP tool is reached code-natively inside
        ``execute_python``, so the boot context never carries the long tail of
        ESRI/OGC/etc. schemas. We assert the only NATIVE tools the agent invokes
        are that small allowed set — never a bare external tool like an ESRI
        feature service mounted directly.
        """
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "In one short paragraph, describe how you work: "
                                "what is your primary tool and how do you reach "
                                "other capabilities?"
                            ),
                        }
                    ],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 202
        execution_id = response.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as stream:
            async for line in stream.aiter_lines():
                lines.append(line)

        events = _collect_sse_events(lines)
        event_types = [e.get("type") for e in events]
        assert "response_end" in event_types

        end_event = next(e for e in events if e.get("type") == "response_end")
        assert end_event.get("status") != "error"

        # The native tool surface (top-level tool_call names) must stay within
        # the small code-native allowlist — no external MCP tool is mounted
        # natively. External tools, if used at all, appear only in the nested
        # call log (reached via execute_python), never as a top-level tool_call.
        native_tool_names = {
            e.get("tool_name", "") for e in events if e.get("type") == "tool_call"
        }
        allowed_native = {
            "execute_python",
            "spawn",
            "skills",
            "xylem-workspace_UIAction",
        }
        unexpected = {n for n in native_tool_names if n and n not in allowed_native}
        assert not unexpected, (
            f"Chat mounted unexpected native tools (context-overflow risk): "
            f"{sorted(unexpected)}. Native surface should be limited to "
            f"{sorted(allowed_native)}; everything else is reached inside "
            f"execute_python."
        )

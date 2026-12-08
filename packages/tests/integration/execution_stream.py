"""Read an Entmoot execution's SSE events to ``response_end``, surviving cuts.

The events stream lives on one Entmoot pod for the whole turn, so evicting that
pod (a node consolidation, a rollout) ends the body mid-turn: either a reset
(``httpx.RemoteProtocolError`` / ``ReadError``) or a clean close before the
terminal event. The server buffers every event with a ``sequence`` and serves
``?after=<sequence>`` from that buffer, which is how a real client recovers;
this reader does the same, so a test asserts on the turn rather than on which
pod happened to serve it.
"""

from __future__ import annotations

import json

import httpx

TERMINAL_EVENT = "response_end"
_CUT_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError)


async def stream_execution_events(
    client: httpx.AsyncClient,
    entmoot_url: str,
    execution_id: str,
    headers: dict,
    *,
    timeout: float = 240.0,
    max_reattach: int = 3,
) -> list[dict]:
    """Return every event of the execution, in order, up to ``response_end``.

    Args:
        client: The HTTP client to stream with.
        entmoot_url: Entmoot's API base, e.g. ``https://host/entmoot/api/v1``.
        execution_id: The execution to read.
        headers: Auth headers for the request.
        timeout: Per-attempt read timeout in seconds.
        max_reattach: Re-attaches allowed after a cut before giving up.

    Returns:
        The events in sequence order, each once. If the stream ends cleanly
        without ``response_end`` and the budget is spent, the events read so
        far; callers assert on completeness.

    Raises:
        AssertionError: The events endpoint answered other than 200.
        httpx.RemoteProtocolError: A cut with no re-attach budget left.
        httpx.ReadError: Likewise.
    """
    events: list[dict] = []
    last_seq: int | None = None
    attempts = 0
    while True:
        params = {"after": last_seq} if last_seq is not None else None
        try:
            async with client.stream(
                "GET",
                f"{entmoot_url}/executions/{execution_id}/events",
                params=params,
                headers=headers,
                timeout=timeout,
            ) as sse:
                assert sse.status_code == 200, (
                    f"events stream failed: {sse.status_code}"
                )
                async for line in sse.aiter_lines():
                    event = _parse(line)
                    if event is None:
                        continue
                    seq = event.get("sequence")
                    if isinstance(seq, int):
                        if last_seq is not None and seq <= last_seq:
                            continue  # replayed from before the cut
                        last_seq = seq
                    events.append(event)
                    if event.get("type") == TERMINAL_EVENT:
                        return events
        except _CUT_ERRORS:
            if attempts >= max_reattach:
                raise
        else:
            # A clean close before the terminal event is a cut too.
            if attempts >= max_reattach:
                return events
        attempts += 1


def _parse(line: str) -> dict | None:
    if not line.startswith("data:"):
        return None
    try:
        return json.loads(line[5:].strip())
    except json.JSONDecodeError:
        return None

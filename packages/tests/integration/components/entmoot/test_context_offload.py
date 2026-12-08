"""Integration tests for durable context offloading (#583, MR !409).

Two guarantees the unit suites exercise only against mocks:

1. Cross-worker durability: an offload reference minted by one
   ``PostgresOffloadStorage`` instance resolves byte-exact from a second
   instance sharing the DSN — the property that makes stub references in
   resent transcripts valid on any worker replica.
2. Jumbo-message survival: a chat turn carrying a user message far above
   ``chat_user_message_offload_tokens`` completes instead of dying, and a
   follow-up turn in the same session still answers from the original
   question — the offload-plus-pin path end to end on real Bedrock calls.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_context_offload.py -v
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx
import pytest

if TYPE_CHECKING:
    from fangorn.entmoot.infrastructure.persistence.offload_store import (
        PostgresOffloadStorage,
    )

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

_LLM_MARKS = pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled",
)


def _postgres_reachable(dsn: str) -> bool:
    """True if the DSN's host:port accepts TCP connections.

    Direct-DB tests need the database endpoint itself (locally via
    ``make port-forward``). CI review environments only expose the gateway
    ELB, so these tests skip there — the gateway-path tests below still run.
    """
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(dsn)
    try:
        with socket.create_connection(
            (parsed.hostname or "localhost", parsed.port or 5432), timeout=2
        ):
            return True
    except OSError:
        return False


@asynccontextmanager
async def _offload_storage(dsn: str) -> AsyncIterator["PostgresOffloadStorage"]:
    """One "worker": its own process pool and an initialized offload store."""
    from fangorn.entmoot.infrastructure.persistence.offload_store import (
        PostgresOffloadStorage,
    )
    from fangorn.heartwood.db import build_pool

    pool = await build_pool(dsn, search_path="entmoot", max_size=1)
    try:
        storage = PostgresOffloadStorage(pool=pool)
        await storage.initialize()
        yield storage
    finally:
        await pool.close()


_DSN = os.getenv(
    "ENTMOOT_POSTGRES_DSN",
    "postgresql://postgres:postgres@localhost:5432/fangorn",
)


@pytest.mark.skipif(
    not _postgres_reachable(_DSN),
    reason="Postgres not reachable (run `make port-forward` locally; the CI "
    "review environment does not expose the database endpoint)",
)
class TestOffloadStorageCrossWorker:
    """PostgresOffloadStorage durability against the live database.

    Simulates the two-worker topology: each storage instance owns its own
    pool (as each worker process does); only the database is shared.
    """

    @pytest.fixture
    async def dsn(self) -> str:
        """Local dev DSN (via make port-forward), overridable via env."""
        return _DSN

    @pytest.fixture
    async def session_id(self, dsn: str):
        """A run-unique session id whose rows are reaped after the test.

        The offloaded_payloads table is shared and real: a hardcoded session
        id would leave rows behind on every run, growing the table unbounded
        (refs are content-addressed, so re-runs never collide but also never
        overwrite). Scope the session to this test and DELETE its rows in
        teardown — the single indexed DELETE the store's schema is built for.
        """
        import uuid

        import asyncpg

        sid = f"integ-offload-{uuid.uuid4().hex[:12]}"
        yield sid
        # Reap every row this test wrote, regardless of how it exited.
        #
        # search_path MUST be set: offloaded_payloads lives in the "entmoot"
        # schema (the entrypoints build their shared pool with the same server_setting
        # for exactly this reason), while a bare asyncpg.connect gets the default
        # `"$user", public` path. Without it the DELETE below raised
        # UndefinedTableError in teardown — the test bodies passed, so the only
        # symptom was an ERROR after each test and a table that grew by a few
        # rows on every single run because nothing was ever reaped.
        conn = await asyncpg.connect(dsn, server_settings={"search_path": "entmoot"})
        try:
            await conn.execute(
                "DELETE FROM offloaded_payloads WHERE session_id = $1", sid
            )
        finally:
            await conn.close()

    async def test_ref_minted_on_one_instance_resolves_on_another(
        self, dsn: str, session_id: str
    ) -> None:
        payload = "integration payload 日本語 \U0001f680 " + ("row,value\n" * 5_000)
        content = payload.encode("utf-8")

        async with _offload_storage(dsn) as worker_a:
            ref = await worker_a.for_session(session_id).store("integ-key", content)

        # Fresh instance, fresh pool — same database. This is worker B
        # picking up turn N+1.
        async with _offload_storage(dsn) as worker_b:
            retrieved, content_type = await worker_b.for_session(session_id).retrieve(
                ref
            )

        assert retrieved == content  # byte-exact
        assert content_type == "text/plain"

    async def test_missing_ref_raises_keyerror(self, dsn: str, session_id: str) -> None:
        async with _offload_storage(dsn) as storage:
            view = storage.for_session(session_id)
            with pytest.raises(KeyError):
                await view.retrieve(f"pg:{session_id}:0000000000000000")
            # Foreign format (pre-durable-storage transcripts) also KeyError.
            with pytest.raises(KeyError):
                await view.retrieve("mem_1_stale")

    async def test_restore_is_idempotent_across_instances(
        self, dsn: str, session_id: str
    ) -> None:
        """Same bytes stored by two 'workers' yield one row and one ref —
        the content-addressed idempotency that makes per-turn re-offload of
        a resent transcript safe on any replica."""
        content = b"resent every turn, stored by whichever worker gets the job"
        refs = []
        for _ in range(2):
            async with _offload_storage(dsn) as storage:
                refs.append(
                    await storage.for_session(session_id).store("turn-key", content)
                )

        assert refs[0] == refs[1]


@_LLM_MARKS
class TestJumboMessageSurvival:
    """A paste far above the offload threshold must not kill the session.

    Automates the manual adversarial test from MR !409: giant paste +
    question in one turn, then a follow-up turn (full transcript resent,
    as the UI does) that requires memory of the first question. Exercises
    offload (turn 1), idempotent re-offload of the resent paste, and
    pinned-stub retention (turn 2) against the live stack.

    Executions are immutable audit records — no teardown needed.
    """

    # ~40K tokens of synthetic CSV: an order of magnitude over the 4K
    # offload threshold, small enough to keep CI latency and token cost sane
    # (the stub, not the paste, reaches Bedrock).
    _PASTE = "vessel_id,timestamp,lat,lon,speed\n" + "\n".join(
        f"VES{i:05d},2026-07-01T00:00:00Z,56.{i % 100:02d},18.{i % 100:02d},12.5"
        for i in range(4_000)
    )
    _QUESTION = "What is the capital of France? Answer in one word."

    async def _run_turn(
        self,
        client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        messages: list[dict],
        timeout_polls: int = 90,
    ) -> tuple[str, str]:
        """Submit a chat execution, poll to terminal, return (status, answer).

        The answer is assembled from ``content`` events — ``output_summary``
        on the status endpoint is not populated for chat executions.
        """
        response = await client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {"type": "agent", "agent_id": "chat", "messages": messages},
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 202, response.text
        execution_id = response.json()["execution_id"]

        body: dict = {}
        for _ in range(timeout_polls):
            await asyncio.sleep(2)
            status_resp = await client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            if status_resp.status_code == 200:
                body = status_resp.json()
                if body["status"] in ("completed", "failed", "cancelled"):
                    break

        answer = body.get("output_summary") or ""
        if not answer:
            events_resp = await client.get(
                f"{entmoot_url}/executions/{execution_id}/events",
                params={"format": "json"},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            if events_resp.status_code == 200:
                answer = "".join(
                    str(e.get("content", ""))
                    for e in events_resp.json()
                    if e.get("type") == "content"
                )
        return body.get("status", "timeout"), answer

    async def test_giant_paste_completes_and_first_question_survives(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        turn1_content = f"Here is my vessel data:\n{self._PASTE}\n\n{self._QUESTION}"

        # Turn 1: giant paste + trivial question. Must complete, and must
        # answer the question (proving the intent survived the offload stub).
        status, answer = await self._run_turn(
            authenticated_client,
            entmoot_url,
            workspace_id,
            [{"role": "user", "content": turn1_content}],
        )
        assert status == "completed", f"turn 1 did not survive the paste: {status}"
        assert "paris" in answer.lower(), (
            f"question buried in the paste was not answered: {answer[:200]}"
        )

        # Turn 2: full transcript resent (stateless-per-turn contract, as the
        # UI does), asking for recall of the first question. The paste is
        # re-offloaded idempotently; the pinned stub must preserve the
        # question so the agent can quote it.
        status2, answer2 = await self._run_turn(
            authenticated_client,
            entmoot_url,
            workspace_id,
            [
                {"role": "user", "content": turn1_content},
                {"role": "assistant", "content": answer},
                {
                    "role": "user",
                    "content": "What question did I ask you in my first "
                    "message? Quote it.",
                },
            ],
        )
        assert status2 == "completed", f"turn 2 failed: {status2}"
        assert "capital of france" in answer2.lower(), (
            f"first question not recalled after offload: {answer2[:300]}"
        )

"""A scope the SDK no longer knows must stop the run before it starts.

A script's ``sdk_scopes`` is the capability grant the sandbox builds its
namespaces from, and it is only valid for the SDK surface the code was authored
against. When a namespace is renamed or removed, rows naming the old one are
corrected by migration — not translated at read time, which would need a
per-version map of every rename the platform has ever made.

What must hold at runtime is the other half of that decision: an unknown name
fails at namespace construction, before a line of the body executes. That
ordering is the whole point. A scope silently dropped instead would let the
script run, persist datasets and declare alert state, and only then die on a
``NameError`` — a partial, repeating failure every night in place of one clear
refusal.

The dead scope is injected with SQL because it cannot be created any other way:
``POST /scripts`` derives ``sdk_scopes`` server-side and ignores a
caller-supplied set.

Run with:
    make dev && make port-forward
    uv run pytest \
      packages/tests/integration/capabilities/aspen/test_dead_sdk_scopes.py -v
"""

from __future__ import annotations

import json
import os
import socket
from urllib.parse import urlparse

import httpx
import pytest
from fixtures import scripts

# Calls no tool, and writes something observable. The scope set is resolved
# before the body runs, so a body reaching an external source would let an
# unrelated outage masquerade as this behaviour — and the assignment gives the
# run something it *would* have done had the scopes been accepted.
_OBSERVABLE_BODY = "answer = 21 * 2\nanswer"


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.timeout(300),
]

# Names the registry no longer knows: one renamed, one removed. Hardcoded — the
# integration suite must not take a build-time dep on the entmoot package.
_DEAD_SCOPES = ("reports", "catalog")

_DSN = os.getenv(
    "ENTMOOT_POSTGRES_DSN",
    "postgresql://postgres:postgres@localhost:5432/fangorn",
)


def _postgres_offered() -> bool:
    """Whether a direct database endpoint is on offer for this run at all.

    Explicit opt-in rather than "did a socket connect", so an unreachable
    Postgres cannot read as a pass: this suite's own policy is that an expected
    service being down FAILS (see ``fixtures/_health.py``). CI review exposes only
    the gateway, so the endpoint genuinely is not offered there and a skip is
    honest; locally ``make port-forward`` provides it and the env var opts in.
    """
    return bool(os.getenv("ENTMOOT_POSTGRES_DSN"))


def _postgres_reachable(dsn: str) -> bool:
    """True if the DSN's host:port accepts TCP connections."""
    parsed = urlparse(dsn)
    try:
        with socket.create_connection(
            (parsed.hostname or "localhost", parsed.port or 5432), timeout=2
        ):
            return True
    except OSError:
        return False


async def _write_scopes(workspace_id: str, script_id: str, scopes: list[str]) -> None:
    """Put a scope set on a stored row that the API would never accept."""
    import asyncpg

    conn = await asyncpg.connect(_DSN)
    try:
        await conn.execute(
            "UPDATE entmoot.scripts SET sdk_scopes = $3 "
            "WHERE workspace_id = $1 AND id = $2",
            workspace_id,
            script_id,
            json.dumps(scopes),
        )
    finally:
        await conn.close()


@pytest.mark.skipif(
    not _postgres_offered(),
    reason="No direct database endpoint offered for this run (CI review exposes "
    "only the gateway). Set ENTMOOT_POSTGRES_DSN after `make port-forward` to "
    "run these locally.",
)
class TestDeadSdkScopesRefuseToRun:
    @pytest.fixture(autouse=True)
    def _database_is_up(self) -> None:
        """Having opted in, an unreachable database is a failure, not a skip.

        The opt-in above says a direct endpoint is on offer; if it then cannot be
        reached, that is the outage this suite's policy refuses to hide.
        """
        if not _postgres_reachable(_DSN):
            pytest.fail(
                f"ENTMOOT_POSTGRES_DSN is set ({_DSN}) but the database is "
                "unreachable — a green run must not hide that. Start the "
                "port-forward, or unset the variable to skip these."
            )

    @pytest.mark.parametrize("dead_scope", _DEAD_SCOPES)
    async def test_a_dead_scope_fails_before_the_body_runs(
        self,
        dead_scope: str,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """The run is refused, and the refusal names the scope.

        Asserting on the reason as well as the status is what separates "refused
        for this" from "failed for some unrelated live-source reason", either of
        which would otherwise read as a pass.
        """
        row = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name=f"dead-scope-{dead_scope}",
            code=_OBSERVABLE_BODY,
        )
        script_id = row["id"]
        script_sweeper.append(script_id)

        await _write_scopes(workspace_id, script_id, ["workspace", "data", dead_scope])

        status = await scripts.run_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
        )

        assert status.get("status") == "failed", (
            f"a script granted the dead {dead_scope!r} scope ran anyway: {status}"
        )
        error = json.dumps(status.get("error") or "")
        assert dead_scope in error, (
            f"the failure does not name {dead_scope!r}, so it may be unrelated: {error}"
        )
        # Nothing was produced: the refusal happened before the body, which is
        # the difference between one clear failure and a half-applied run.
        assert not (status.get("output_refs") or []), status

    async def test_the_current_scope_set_still_runs(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        """The guard rejects dead names only — a live grant set is unaffected.

        Without this, a change that refused every scope would pass the tests
        above while breaking every script on the platform.
        """
        row = await scripts.save_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            name="live-scope-set",
            code=_OBSERVABLE_BODY,
        )
        script_id = row["id"]
        script_sweeper.append(script_id)

        status = await scripts.run_script_rest(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_id,
        )
        assert status.get("status") == "completed", status

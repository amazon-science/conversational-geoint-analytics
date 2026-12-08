"""Verify SSE pub/sub subscriptions are released on client disconnect.

Both entmoot SSE endpoints (``GET /executions/{id}/events`` and
``GET /workspace/{id}/events``) subscribe to a Valkey channel and release it
in the stream generator's ``finally``. These tests hard-disconnect mid-stream
and assert the subscriber count on the exact channel returns to baseline
within one heartbeat interval, with no growth across repeated disconnects.

Subscriber counts are read with ``PUBSUB NUMSUB`` through an entmoot pod
(its redis client and ``ENTMOOT_VALKEY_URL``), which reaches in-cluster
Valkey and ElastiCache alike.

Sustained-concurrency behavior is verified by the eval harness
(packages/tests/eval/harness), not by this CI test.
"""

import asyncio
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fixtures._health import require_reachable

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.failure_mode,
]

PLATFORM_NAMESPACE = "fangorn-platform"
# Probe through an entmoot pod, not a valkey pod: with valkey.mode=aws
# (ElastiCache) no valkey pod exists, but entmoot always has a redis client
# and ENTMOOT_VALKEY_URL for the Valkey it actually uses.
ENTMOOT_POD_SELECTOR = "app.kubernetes.io/component=entmoot"

# Must track HEARTBEAT_INTERVAL in entmoot/api/routes/execute.py and
# workspace.py: disconnects are detected at the next yield, so cleanup is
# bounded by one heartbeat interval. The margin absorbs kubectl latency.
HEARTBEAT_INTERVAL_S = 15.0
CLEANUP_DEADLINE_S = HEARTBEAT_INTERVAL_S + 15.0
POLL_INTERVAL_S = 1.0
# How long a subscribe may take to appear after the response headers. Short,
# because it is one in-process await on the server — long enough only to cover
# the probe's own round trip to a remote cluster.
SUBSCRIBE_DEADLINE_S = 10.0

# Channel formats — see EventBuffer.channel_key (entmoot/application/buffer.py)
# and ActivityPublisher.channel_key (heartwood/streaming/activity.py).
RESPONSE_CHANNEL_PREFIX = "fangorn:response"
WORKSPACE_CHANNEL_PREFIX = "fangorn:workspace"

# Cheapest possible single-turn execution — the subject under test is
# pub/sub cleanup, not agent output.
_AGENT_PARAMS = {
    "type": "agent",
    "agent_id": "chat",
    "messages": [{"role": "user", "content": "Reply with exactly: ok"}],
}

_SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")


# =============================================================================
# Valkey inspection helpers (kubectl exec into an entmoot pod)
# =============================================================================


@pytest.fixture(scope="module")
def valkey_probe_pod() -> str:
    """Resolve a running entmoot pod to probe Valkey through.

    Tooling gaps (no kubectl, cluster unreachable) skip. An empty pod list
    after kubectl answered means entmoot itself is missing, so that case
    goes through ``require_reachable`` and fails in CI;
    FANGORN_ALLOW_MISSING downgrades it to a skip for partial local stacks.
    """
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not available for Valkey pub/sub inspection")
    try:
        result = subprocess.run(
            [
                "kubectl",
                "get",
                "pod",
                "-n",
                PLATFORM_NAMESPACE,
                "-l",
                ENTMOOT_POD_SELECTOR,
                "--field-selector=status.phase=Running",
                "-o",
                "jsonpath={.items[0].metadata.name}",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
    except (subprocess.SubprocessError, OSError) as e:
        pytest.skip(f"kubectl cannot reach the cluster: {e}")
    pod = result.stdout.strip()
    require_reachable(
        bool(pod),
        f"No running entmoot pod matching {ENTMOOT_POD_SELECTOR} in "
        f"{PLATFORM_NAMESPACE} to probe Valkey through",
    )
    return pod


# PUBSUB NUMSUB is NODE-LOCAL in cluster mode: it reports only the subscribers
# held on the node answering the command. The probe opens its own connection, so
# in a clustered deployment it can land on a different node than the streaming
# pod and read 0 while the subscription genuinely exists. Every AWS environment
# uses ElastiCache Serverless (cluster mode) — see aws/lib/stacks/cache-stack.ts
# — so the count is only a meaningful observation against the single-node
# in-cluster Valkey that dev uses.
_CLUSTER_MODE_SNIPPET = (
    "import os, redis; "
    "r = redis.from_url(os.environ['ENTMOOT_VALKEY_URL']); "
    "print(r.info('cluster').get('cluster_enabled', 0))"
)

_NUMSUB_SNIPPET = (
    "import os, sys, redis; "
    "r = redis.from_url(os.environ['ENTMOOT_VALKEY_URL']); "
    "print(r.pubsub_numsub(sys.argv[1])[0][1])"
)


def _subscriber_count(pod: str, channel: str) -> int:
    """Return the number of clients subscribed to an exact channel."""
    result = subprocess.run(
        [
            "kubectl",
            "exec",
            "-n",
            PLATFORM_NAMESPACE,
            pod,
            "--",
            "python",
            "-c",
            _NUMSUB_SNIPPET,
            channel,
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    out = result.stdout.strip()
    assert out.isdigit(), f"Unexpected NUMSUB output: {result.stdout!r}"
    return int(out)


def _numsub_is_observable(pod: str) -> bool:
    """Whether a subscriber count read from one node means anything here.

    False on a clustered/serverless Valkey, where the answer is per-node.
    """
    try:
        result = subprocess.run(
            [
                "kubectl",
                "exec",
                "-n",
                PLATFORM_NAMESPACE,
                pod,
                "--",
                "python",
                "-c",
                _CLUSTER_MODE_SNIPPET,
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
    except (subprocess.SubprocessError, OSError):
        # Could not ask. Treat as observable so a broken probe surfaces as the
        # test failure it is, rather than a silent skip.
        return True
    return result.stdout.strip() in ("0", "False", "")


@pytest.fixture(scope="module")
def numsub_probe_pod(valkey_probe_pod: str) -> str:
    """``valkey_probe_pod``, gated on the subscriber count being readable.

    A subscriber-count assertion on cluster-mode Valkey is not a weaker test,
    it is a meaningless one: the probe reads one node and the subscriber lives
    wherever the streaming pod connected. Skipped with the mechanism named
    rather than asserted against a number that cannot be right.
    """
    if not _numsub_is_observable(valkey_probe_pod):
        pytest.skip(
            "Valkey is in cluster mode (ElastiCache Serverless): PUBSUB NUMSUB "
            "is node-local, so a count read through a second connection cannot "
            "observe the streaming pod's subscription. Covered against the "
            "single-node in-cluster Valkey in dev."
        )
    return valkey_probe_pod


async def _wait_for_subscribers(
    pod: str,
    channel: str,
    at_most: int,
    deadline_s: float = CLEANUP_DEADLINE_S,
) -> int:
    """Poll until the channel has at most ``at_most`` subscribers.

    Returns the final observed count (which may still exceed ``at_most`` if
    the deadline expired — the caller asserts on it for a precise message).
    """
    deadline = time.monotonic() + deadline_s
    count = _subscriber_count(pod, channel)
    while count > at_most and time.monotonic() < deadline:
        await asyncio.sleep(POLL_INTERVAL_S)
        count = _subscriber_count(pod, channel)
    return count


async def _wait_for_at_least_one_subscriber(
    pod: str,
    channel: str,
    deadline_s: float = SUBSCRIBE_DEADLINE_S,
) -> int:
    """Poll until the channel has a subscriber, or the deadline passes.

    The mirror of :func:`_wait_for_subscribers`, for the arrival rather than
    the release. A 200 on an SSE request only means the response headers were
    written — the handler subscribes to Valkey after that, so a single read
    taken right after the status check races it.

    Returns the final observed count so the caller can assert on it.
    """
    deadline = time.monotonic() + deadline_s
    count = _subscriber_count(pod, channel)
    while count < 1 and time.monotonic() < deadline:
        await asyncio.sleep(POLL_INTERVAL_S)
        count = _subscriber_count(pod, channel)
    return count


async def _read_briefly(
    resp: httpx.Response, max_seconds: float = 2.0, max_lines: int | None = 5
) -> list[str]:
    """Read whatever SSE lines arrive within a short window, then stop.

    The point is to consume *some* of the stream (as a real client would)
    before the hard disconnect — not to reach response_end.
    """
    lines: list[str] = []
    try:
        async with asyncio.timeout(max_seconds):
            async for line in resp.aiter_lines():
                if line:
                    lines.append(line)
                if max_lines is not None and len(lines) >= max_lines:
                    break
    except (TimeoutError, httpx.HTTPError):
        pass
    return lines


async def _read_replay(resp: httpx.Response) -> list[str]:
    """Read a run that finished before the stream opened to its end.

    Such a run is replayed from the buffer with no subscription, and its
    response_end can sit past the first few lines ``_read_briefly`` stops at.
    """
    return await _read_briefly(resp, max_seconds=10.0, max_lines=None)


# =============================================================================
# Workspace event stream — non-LLM, deterministic disconnect subject
# =============================================================================


@pytest.fixture(scope="module")
async def isolated_workspace_id(auth_provider) -> AsyncIterator[str]:
    """Mint a fresh workspace so the asserted activity channel is unique.

    The shared home workspace's channel can gain subscribers from concurrent
    tests or pipelines mid-wait, which would false-trip the leak assertions.
    A per-module workspace makes ``baseline == 0`` deterministic.
    """
    from fixtures.auth import create_isolated_workspace, delete_isolated_workspace

    token = await auth_provider.get_token("analyst")
    async with httpx.AsyncClient(timeout=30.0) as client:
        ws_id = await create_isolated_workspace(
            client, token, name=f"sse-pubsub-cleanup-{uuid.uuid4().hex[:8]}"
        )
        try:
            yield ws_id
        finally:
            await delete_isolated_workspace(client, token, ws_id)


class TestWorkspaceStreamDisconnectCleanup:
    """Disconnect cleanup for the indefinite workspace SSE stream.

    The workspace stream never ends on its own, so a released subscription
    can only mean the disconnect path ran the generator's ``finally``. This
    makes it the deterministic (non-LLM) regression guard for the leak.
    """

    async def test_disconnect_releases_subscription(
        self,
        numsub_probe_pod: str,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        isolated_workspace_id: str,
    ) -> None:
        """A single abandoned stream releases its subscription within one
        heartbeat interval."""
        workspace_id = isolated_workspace_id
        channel = f"{WORKSPACE_CHANNEL_PREFIX}:{workspace_id}:activity"
        baseline = _subscriber_count(numsub_probe_pod, channel)
        assert baseline == 0, (
            f"Freshly minted workspace channel {channel} already has "
            f"{baseline} subscribers — isolation is broken"
        )

        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=httpx.Timeout(10.0, read=30.0),
        ) as resp:
            assert resp.status_code == 200
            # The endpoint subscribes before returning the response, so the
            # subscription must be live as soon as headers arrive.
            during = _subscriber_count(numsub_probe_pod, channel)
            assert during >= baseline + 1, (
                f"Stream open but channel {channel} has {during} subscribers "
                f"(baseline {baseline}) — subscription never happened?"
            )
            await _read_briefly(resp)
        # Context exit without reading to stream end = hard disconnect.

        final = await _wait_for_subscribers(numsub_probe_pod, channel, at_most=baseline)
        assert final <= baseline, (
            f"Leaked pub/sub subscription: {channel} still has {final} "
            f"subscribers (baseline {baseline}) {CLEANUP_DEADLINE_S}s after "
            f"client disconnect — the stream generator's finally never ran"
        )

    async def test_repeated_disconnects_do_not_leak(
        self,
        numsub_probe_pod: str,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        isolated_workspace_id: str,
    ) -> None:
        """Repeated abandoned streams show no subscriber growth — the leak
        signature (each disconnect leaving one subscription pinned forever
        until the pool exhausts)."""
        workspace_id = isolated_workspace_id
        n_cycles = 10
        channel = f"{WORKSPACE_CHANNEL_PREFIX}:{workspace_id}:activity"
        baseline = _subscriber_count(numsub_probe_pod, channel)
        observed: list[int] = []

        for i in range(n_cycles):
            async with authenticated_client.stream(
                "GET",
                f"{entmoot_url}/workspace/{workspace_id}/events",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=httpx.Timeout(10.0, read=30.0),
            ) as resp:
                assert resp.status_code == 200, f"Stream {i} failed to open"
                during = _subscriber_count(numsub_probe_pod, channel)
                assert during >= baseline + 1, (
                    f"Cycle {i}: stream open but no live subscription "
                    f"({during} <= baseline {baseline})"
                )
                observed.append(during)
            # Hard disconnect; do NOT wait for server-side cleanup between
            # cycles — lingering generators must all still clean up.

        final = await _wait_for_subscribers(numsub_probe_pod, channel, at_most=baseline)
        assert final <= baseline, (
            f"Leak signature detected: after {n_cycles} abandoned streams the "
            f"channel {channel} still has {final} subscribers (baseline "
            f"{baseline}). In-flight counts per cycle: {observed}."
        )


# =============================================================================
# Per-execution event stream
# =============================================================================


@pytest.mark.llm
@pytest.mark.skipif(_SKIP_LLM, reason="LLM tests disabled (SKIP_LLM_TESTS=true)")
class TestExecutionStreamDisconnectCleanup:
    """Disconnect cleanup for GET /executions/{id}/events.

    The channel ``fangorn:response:{execution_id}`` is unique per execution,
    so its subscriber count is exact: 0 -> 1 on stream open, back to 0 after
    the hard disconnect.
    """

    async def _submit_execution(
        self,
        client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> str:
        response = await client.post(
            f"{entmoot_url}/executions",
            json={"params": _AGENT_PARAMS},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        )
        assert response.status_code == 202, (
            f"Execution submission failed: {response.status_code} {response.text}"
        )
        return response.json()["execution_id"]

    async def test_disconnect_mid_stream_releases_subscription(
        self,
        numsub_probe_pod: str,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Abandoning an execution stream mid-flight releases its pub/sub
        connection instead of holding it until pod restart."""
        execution_id = await self._submit_execution(
            authenticated_client, entmoot_url, workspace_id
        )
        channel = f"{RESPONSE_CHANNEL_PREFIX}:{execution_id}"
        assert _subscriber_count(numsub_probe_pod, channel) == 0

        saw_response_end = False
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=httpx.Timeout(10.0, read=30.0),
        ) as resp:
            assert resp.status_code == 200
            # Exactly one subscriber must be live while streaming — unless
            # the execution finished inside the probe's latency window, in
            # which case response_end already closed the stream and cleanup
            # legitimately ran. Waited for rather than sampled once: the
            # subscribe happens after the response headers, so a single read
            # races it.
            during = await _wait_for_at_least_one_subscriber(numsub_probe_pod, channel)
            lines = await _read_briefly(resp) if during else await _read_replay(resp)
            saw_response_end = any("response_end" in line for line in lines)
            assert during == 1 or saw_response_end, (
                f"Expected exactly one subscriber on {channel} while "
                f"streaming (got {during}) and the stream did not terminate "
                f"early — subscription never happened"
            )
        # Hard disconnect mid-stream (or post-terminal if it raced ahead).

        final = await _wait_for_subscribers(numsub_probe_pod, channel, at_most=0)
        assert final == 0, (
            f"Leaked pub/sub subscription for execution {execution_id}: "
            f"{channel} still has {final} subscribers {CLEANUP_DEADLINE_S}s "
            f"after client disconnect"
        )

    async def test_terminal_execution_stream_never_holds_subscription(
        self,
        numsub_probe_pod: str,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Replays of a terminal execution close their pub/sub handle
        eagerly (execute.py unsubscribes before streaming the buffered
        replay) — repeated replays must leave zero subscribers."""
        execution_id = await self._submit_execution(
            authenticated_client, entmoot_url, workspace_id
        )
        channel = f"{RESPONSE_CHANNEL_PREFIX}:{execution_id}"

        # Any terminal state is the precondition here; execution success is
        # covered by other component tests.
        deadline = time.monotonic() + 90.0
        status = None
        while time.monotonic() < deadline:
            response = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            )
            assert response.status_code == 200
            status = response.json()["status"]
            if status in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(POLL_INTERVAL_S)
        assert status in ("completed", "failed", "cancelled"), (
            f"Execution {execution_id} not terminal after 90s (status={status})"
        )

        for i in range(10):
            async with authenticated_client.stream(
                "GET",
                f"{entmoot_url}/executions/{execution_id}/events",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=httpx.Timeout(10.0, read=30.0),
            ) as resp:
                assert resp.status_code == 200, f"Replay {i} failed to open"
                await _read_briefly(resp)

        final = await _wait_for_subscribers(numsub_probe_pod, channel, at_most=0)
        assert final == 0, (
            f"Terminal-execution replays leaked {final} subscriber(s) on "
            f"{channel} — the eager pubsub close for terminal executions "
            f"did not run"
        )

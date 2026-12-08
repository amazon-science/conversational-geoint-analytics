"""Real-Bedrock-Mantle integration coverage: probe + route across API surfaces.

Mantle (provider ``bedrock_mantle`` — the OpenAI-compatible endpoint
``bedrock-mantle.<region>.api.aws``) serves models on two surfaces: the
Responses API and Chat Completions. Mantle's model listing does not declare
which a given model speaks, so the adapter establishes it by probing and records
it on the discovered ``ModelRef.api_surface``; ``create_model`` then builds the
matching client. This test proves that whole loop live: a discovered Mantle
model is probed (recording its surface), made the routing primary, and a CHAT
execution is routed to it and completes bound to that model — the assertion that
matters is that it works *whatever* surface the model speaks, which the
Responses-only path could not do.

Gated:
- ``llm`` marker + ``SKIP_LLM_TESTS`` (Bedrock/Mantle credentials required).
- Skip when Mantle is not offered (no ``bedrock_mantle`` row) or is offered but
  not invocable here (unprovisioned invocation). This is the *live* end-to-end
  gate; the surface classifier, error-body parse, retry, and create_model
  dispatch are pinned by the unit suite, so a code regression reds ``make unit``
  regardless and skipping the live leg hides nothing.

Shared-cluster behaviour (intrinsic to a policy-only router, where the only way
to route to Mantle is to make it the platform primary on the global
``llm_settings`` singleton):
- **Governance stays closed:** the test never opens governance to allow-all —
  it keeps the platform's own ``model_policy`` (closed default + every existing
  rule) and adds a single allow-rule for the model under test, so a concurrent
  leg's denies remain in force throughout.
- **Primary swap (accepted):** the ``components llm`` and ``capabilities … llm``
  matrix legs run in parallel, so while this test holds Mantle primary another
  leg's policy-routed execution may bind to Mantle instead of the bootstrap
  primary. This transient swap is a deliberately accepted tradeoff — the window
  is one CHAT execution and the policy is restored in the ``finally``.
- **Durable promotion:** each passing probe verifies a model selectable in the
  shared snapshot and is carried across refreshes; ``_probe_for_surface`` bounds
  and short-circuits this but does not revert it, so later tests must not assert
  on the exact selectable set.
The original policy is snapshotted and restored in a ``finally`` that fails
loudly (bounded revision-conflict retry) rather than leaking Mantle primary.

Run with:
    make dev && make port-forward   # plus valid Bedrock (Mantle) credentials
    SKIP_LLM_TESTS=false uv run pytest \
      packages/tests/integration/components/entmoot/test_llm_mantle_invocation.py -v
"""

import asyncio
import os
import time
import uuid

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.llm,
    pytest.mark.usefixtures("require_entmoot"),
]

_TERMINAL = {"completed", "failed", "cancelled"}
_EXEC_WAIT_SECONDS = 90.0
_EXEC_POLL_INTERVAL_SECONDS = 2.0
_KNOWN_SURFACES = {"responses", "chat_completions"}


def _governance_allowing(original_policy: dict, ref: dict) -> dict:
    """The platform's own governance plus a single allow-rule for ``ref``.

    Keeps the closed default and every existing rule intact — only the model
    under test is additionally permitted, never a blanket allow-all — so a
    concurrent leg's governance denies stay in force during the test window.
    The rule is prepended (first-match wins) and de-duplicated against any
    identical existing selector so the settings validator accepts it.
    """
    allow_rule = {
        "model_id_pattern": ref["model_id"],
        "action": "allow",
        "provider": ref["provider"],
    }
    allow_selector = (ref["model_id"], ref["provider"], "", "", "")

    def _selector(rule: dict) -> tuple[str, str, str, str, str]:
        return (
            rule.get("model_id_pattern", ""),
            rule.get("provider") or "",
            rule.get("routing_scope") or "",
            rule.get("geography") or "",
            rule.get("region") or "",
        )

    kept = [
        r for r in original_policy.get("rules", []) if _selector(r) != allow_selector
    ]
    return {
        "default_action": original_policy.get("default_action", "deny"),
        "rules": [allow_rule, *kept],
    }


@pytest.fixture
async def mantle_agent(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
):
    """A chat agent with no pinned model, so it routes through the platform policy."""
    agent_id = f"mantle-invoke-{uuid.uuid4().hex[:8]}"
    body = {
        "id": agent_id,
        "name": "Mantle Invocation Test",
        "description": "Agent for the Mantle surface-selection integration test",
        "system_prompt": "You are a helpful analyst. Answer directly and briefly.",
        "execution_mode": "chat",
        "max_iterations": 5,
    }
    created = await authenticated_client.post(
        f"{entmoot_url}/agents",
        json=body,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert created.status_code == 201, f"agent create failed: {created.text}"
    try:
        yield created.json()
    finally:
        await authenticated_client.delete(
            f"{entmoot_url}/agents/{agent_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
)
class TestMantleSurfaceInvocation:
    @pytest.mark.timeout(180)
    async def test_probe_records_surface_and_routes_execution(
        self,
        admin_client: httpx.AsyncClient,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
        workspace_id: str,
        mantle_agent: dict,
    ) -> None:
        admin_headers = {"X-Fangorn-Workspace": admin_workspace_id}
        run_headers = {"X-Fangorn-Workspace": workspace_id}

        mantle = await self._mantle_models(admin_client, entmoot_url, admin_headers)
        if not mantle:
            pytest.skip(
                "No bedrock_mantle model in the discovery snapshot — Mantle is "
                "not offered in this environment/region."
            )

        # Probe for an invocable model, preferring one that speaks
        # chat_completions so a green run builds the OpenAIModel client, not only
        # the Responses one. When
        # Mantle is offered but nothing is invocable here (an environment that has
        # not provisioned Mantle invocation — auth, or the bedrock-mantle IAM
        # grant not yet deployed), skip: this is a live end-to-end gate, while the
        # surface classifier, error-body parse, retry, and create_model dispatch
        # are pinned deterministically by the unit suite (test_bedrock_mantle.py,
        # test_execution_model_routing.py), so a code regression reds `make unit`
        # regardless — skipping the live leg here hides nothing.
        ref, surface, failures = await self._probe_for_surface(
            admin_client, entmoot_url, admin_headers, mantle
        )
        if ref is None:
            pytest.skip(
                "bedrock_mantle models are offered but none are invocable here "
                "(Mantle invocation not provisioned in this environment):\n" + failures
            )
        assert surface in _KNOWN_SURFACES, f"probe recorded unknown surface {surface!r}"

        snap = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings", headers=admin_headers
        )
        assert snap.status_code == 200, snap.text
        original = snap.json()

        try:
            # Promote the Mantle model to primary under the platform's own
            # (closed) governance plus a single allow-rule for it — we stay closed
            # throughout, admitting only the one model we route through.
            put = await admin_client.put(
                f"{entmoot_url}/admin/llm/settings",
                json={
                    "expected_revision": original["revision"],
                    "primary": ref,
                    "fallbacks": original.get("fallbacks", []),
                    "model_policy": _governance_allowing(
                        original.get("model_policy") or {}, ref
                    ),
                },
                headers=admin_headers,
            )
            assert put.status_code == 200, f"set Mantle primary failed: {put.text}"

            submit = await authenticated_client.post(
                f"{entmoot_url}/executions",
                json={
                    "execution_type": "agent",
                    "params": {
                        "type": "agent",
                        "agent_id": mantle_agent["id"],
                        "messages": [{"role": "user", "content": "Say hello briefly."}],
                    },
                },
                headers=run_headers,
            )
            assert submit.status_code == 202, f"submit failed: {submit.text}"
            execution_id = submit.json()["execution_id"]

            status = await self._await_terminal(
                authenticated_client, entmoot_url, run_headers, execution_id
            )

            # The verdict: the run completed AND bound to the Mantle model,
            # whichever surface it speaks — proof create_model built a working
            # client for that surface, not merely that a run happened.
            assert status["status"] == "completed", (
                f"execution did not complete: status={status['status']} "
                f"error={status.get('error')!r}"
            )
            resolved = status.get("resolved_model_ref")
            assert resolved is not None, "no resolved_model_ref on a completed run"
            assert resolved["provider"] == "bedrock_mantle"
            assert resolved["model_id"] == ref["model_id"]
        finally:
            await self._restore_policy(
                admin_client, entmoot_url, admin_headers, original
            )

    @staticmethod
    async def _mantle_models(
        client: httpx.AsyncClient, entmoot_url: str, headers: dict[str, str]
    ) -> list[dict]:
        listing = await client.get(
            f"{entmoot_url}/admin/llm/models",
            params={"selectable": "false"},
            headers=headers,
        )
        assert listing.status_code == 200, listing.text
        return [m for m in listing.json() if m["ref"]["provider"] == "bedrock_mantle"]

    async def _probe_for_surface(
        self,
        client: httpx.AsyncClient,
        entmoot_url: str,
        headers: dict[str, str],
        candidates: list[dict],
        *,
        limit: int = 6,
    ) -> tuple[dict | None, str | None, str]:
        """Probe candidates, preferring a chat_completions model.

        Returns ``(ref, surface, failures)``: the chosen ref and its recorded
        surface (a chat_completions model if any probes green, else the first
        green Responses model), or ``(None, None, <joined probe errors>)`` when
        none pass. NOTE: every passing probe is a durable, unreverted promotion
        of that model in the shared discovery snapshot (tool_use verified,
        selectable, carried across refreshes) — bounded by ``limit`` and stopping
        as soon as a chat_completions model is found; later tests must not assert
        on the exact selectable set.
        """
        fallback: tuple[dict, str] | None = None
        failures: list[str] = []
        for candidate in candidates[:limit]:
            ref = candidate["ref"]
            probe = await client.post(
                f"{entmoot_url}/admin/llm/models/test", json=ref, headers=headers
            )
            assert probe.status_code == 200, probe.text
            result = probe.json()
            if not result["success"]:
                failures.append(
                    f"{ref['model_id']} ({ref['region']}): {result.get('error')}"
                )
                continue
            surfaced = await self._model_by_ref(client, entmoot_url, headers, ref)
            surface = surfaced["ref"].get("api_surface") if surfaced else None
            if surface == "chat_completions":
                return ref, surface, ""
            if fallback is None:
                fallback = (ref, surface)
        if fallback is not None:
            return fallback[0], fallback[1], ""
        return None, None, "\n".join(failures)

    @staticmethod
    async def _model_by_ref(
        client: httpx.AsyncClient,
        entmoot_url: str,
        headers: dict[str, str],
        ref: dict,
    ) -> dict | None:
        listing = await client.get(
            f"{entmoot_url}/admin/llm/models",
            params={"selectable": "false"},
            headers=headers,
        )
        assert listing.status_code == 200, listing.text
        for model in listing.json():
            model_ref = model["ref"]
            if (
                model_ref["provider"] == ref["provider"]
                and model_ref["model_id"] == ref["model_id"]
                and model_ref["region"] == ref["region"]
            ):
                return model
        return None

    @staticmethod
    async def _await_terminal(
        client: httpx.AsyncClient,
        entmoot_url: str,
        headers: dict[str, str],
        execution_id: str,
    ) -> dict:
        deadline = time.monotonic() + _EXEC_WAIT_SECONDS
        last: dict = {}
        while time.monotonic() < deadline:
            resp = await client.get(
                f"{entmoot_url}/executions/{execution_id}", headers=headers
            )
            assert resp.status_code == 200, resp.text
            last = resp.json()
            if last.get("status") in _TERMINAL:
                return last
            await asyncio.sleep(_EXEC_POLL_INTERVAL_SECONDS)
        pytest.fail(
            f"execution {execution_id} did not reach a terminal state within "
            f"{_EXEC_WAIT_SECONDS:.0f}s (last status: {last.get('status')!r})"
        )

    @staticmethod
    async def _restore_policy(
        client: httpx.AsyncClient,
        entmoot_url: str,
        headers: dict[str, str],
        original: dict,
    ) -> None:
        # Fail loudly on a leaked policy: this test left Mantle the platform
        # primary under allow-all, and a silent restore would poison every later
        # test in the pipeline. The PUT uses optimistic concurrency, so a
        # concurrent admin write is a 409 we must re-read and retry, not swallow.
        body = {
            "primary": original.get("primary"),
            "fallbacks": original.get("fallbacks", []),
            "model_policy": original.get("model_policy"),
            # A snapshot with no primary needs explicit clear confirmation.
            "confirm_clear": original.get("primary") is None,
        }
        for _ in range(5):
            current = await client.get(
                f"{entmoot_url}/admin/llm/settings", headers=headers
            )
            assert current.status_code == 200, (
                f"could not re-read settings to restore the policy: {current.text}"
            )
            put = await client.put(
                f"{entmoot_url}/admin/llm/settings",
                json={"expected_revision": current.json()["revision"], **body},
                headers=headers,
            )
            if put.status_code == 200:
                return
            if put.status_code != 409:
                pytest.fail(
                    f"failed to restore policy (HTTP {put.status_code}): {put.text}"
                )
        pytest.fail(
            "exhausted retries restoring the policy; the cluster may be left with "
            f"Mantle primary + allow-all for the rest of the pipeline. Snapshot: {body}"
        )

"""Real-OpenAI-compatible-gateway integration coverage: policy + invocation.

Proves the openai_compatible gateway is discovered, invocable (a real forced
tool-call probe against the in-cluster LiteLLM proxy fronting Ollama), and
accepted into the platform routing chain (as the last fallback, so concurrent
jobs on the shared cluster keep their primary). Restores the policy in a
``finally``.

Run with:
    make dev && make port-forward
    SKIP_LLM_TESTS=false uv run pytest \
      packages/tests/integration/components/entmoot/test_llm_openai_compatible_invocation.py -v
"""

import os

import httpx
import pytest
from fixtures._health import require_reachable
from fixtures.components import (
    litellm_gateway_enabled,
    openai_compatible_model_ids,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.llm,
    pytest.mark.usefixtures("require_entmoot"),
]

_PROBE_HTTP_TIMEOUT = 270.0


def _governance_allowing(original_policy: dict, ref: dict) -> dict:
    """The platform's governance with a de-duplicated allow-rule for ``ref`` prepended."""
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


@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
)
class TestOpenAICompatiblePolicyAndInvocation:
    @pytest.mark.timeout(300)
    async def test_set_policy_to_gateway_and_invoke_it(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        admin_headers = {"X-Fangorn-Workspace": admin_workspace_id}

        ref = await self._first_openai_compatible_model(
            admin_client, entmoot_url, admin_headers
        )
        require_reachable(
            ref is not None or not litellm_gateway_enabled(),
            "No openai_compatible model in the discovery snapshot, but "
            "litellm.enabled is true in this environment — the gateway "
            "should be offered",
        )
        if ref is None:
            pytest.skip(
                "No openai_compatible model in the discovery snapshot — the "
                "gateway is not offered in this environment "
                "(litellm.enabled: false)."
            )

        probe = await admin_client.post(
            f"{entmoot_url}/admin/llm/models/test",
            json=ref,
            headers=admin_headers,
            timeout=_PROBE_HTTP_TIMEOUT,
        )
        assert probe.status_code == 200, probe.text
        probe_result = probe.json()
        require_reachable(
            probe_result["success"] or not litellm_gateway_enabled(),
            f"openai_compatible model {ref['model_id']!r} is offered but not "
            f"invocable, and litellm.enabled is true in this environment: "
            f"{probe_result.get('error')}",
        )
        if not probe_result["success"]:
            pytest.skip(
                f"openai_compatible model {ref['model_id']!r} is offered but not "
                f"invocable here: {probe_result.get('error')}"
            )

        snap = await admin_client.get(
            f"{entmoot_url}/admin/llm/settings", headers=admin_headers
        )
        assert snap.status_code == 200, snap.text
        original = snap.json()
        # The routing policy is platform-wide and the integration jobs share one
        # cluster, so a turn any other job submits while this write is live
        # routes by it. Making the gateway model the primary sent those turns to
        # a 3B CPU model (it broke the chat-invocation test in
        # test_capability_build_lifecycle.py). Append it as the LAST fallback
        # instead: a turn reaches it only if every earlier candidate fails
        # before output, so concurrent turns keep the real primary.
        if original.get("primary") is None:
            pytest.skip(
                "No platform primary to keep in front of the gateway model; "
                "writing it would make it the effective primary for every "
                "concurrent turn."
            )
        fallbacks = [
            f
            for f in original.get("fallbacks", [])
            if (f["provider"], f["model_id"]) != (ref["provider"], ref["model_id"])
        ]

        try:
            put = await admin_client.put(
                f"{entmoot_url}/admin/llm/settings",
                json={
                    "expected_revision": original["revision"],
                    "primary": original["primary"],
                    "fallbacks": [*fallbacks, ref],
                    "model_policy": _governance_allowing(
                        original.get("model_policy") or {}, ref
                    ),
                },
                headers=admin_headers,
            )
            assert put.status_code == 200, (
                f"add openai_compatible fallback failed: {put.text}"
            )

            stored = put.json()
            assert stored["primary"] == original["primary"]
            last = stored["fallbacks"][-1]
            assert last["provider"] == "openai_compatible"
            assert last["model_id"] == ref["model_id"]
        finally:
            await self._restore_policy(
                admin_client, entmoot_url, admin_headers, original
            )

    @staticmethod
    async def _first_openai_compatible_model(
        client: httpx.AsyncClient, entmoot_url: str, headers: dict[str, str]
    ) -> dict | None:
        listing = await client.get(
            f"{entmoot_url}/admin/llm/models",
            params={"selectable": "false"},
            headers=headers,
        )
        assert listing.status_code == 200, listing.text
        declared = set(openai_compatible_model_ids())
        for model in listing.json():
            ref = model["ref"]
            if (
                ref["provider"] == "openai_compatible"
                and ref["model_id"] in declared
                and not model.get("stale")
                and model.get("availability") != "stale"
            ):
                return ref
        return None

    @staticmethod
    async def _restore_policy(
        client: httpx.AsyncClient,
        entmoot_url: str,
        headers: dict[str, str],
        original: dict,
    ) -> None:
        body = {
            "primary": original.get("primary"),
            "fallbacks": original.get("fallbacks", []),
            "model_policy": original.get("model_policy"),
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
            "exhausted retries restoring the policy; the cluster may be left "
            f"with the gateway model in its fallback chain for the rest of the pipeline. "
            f"Snapshot: {body}"
        )

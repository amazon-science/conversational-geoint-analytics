"""Real-Bedrock integration coverage for the LLM model-verification probe.

POST /admin/llm/models/test runs one provider round-trip inline and returns a
``ModelTestResult``. Only a live call proves the two boundaries that matter:
that the configured routing primary passes (``success: true``), and that a
non-invocable ref is reported as a graceful failure (a 200 with
``success: false``) rather than surfacing as a 500. Both are Bedrock-touching,
so they carry the ``llm`` marker and the ``SKIP_LLM_TESTS`` gate.

Shared-cluster safety: the success case probes the policy's **primary** (read
from ``GET /admin/llm/settings``) — the ref executions actually bind, not an
arbitrary ``selectable[0]`` (``selectable`` is derived from provider-declared
metadata, so a snapshot entry may never have been invoked and can be rejected
live for needing an inference profile or throttling). Re-probing the primary is
a net no-op (bootstrap already verified it), and promoting the intended primary
is benign — it cannot redirect another job to a surprise model. The failure case
probes a ref that cannot pass (which promotes nothing). Post-conditions are
ref-scoped — the returned ref matches what was probed, the non-invocable ref
never becomes selectable — never exact equality on the selectable set or the
``llm_settings`` revision, which are platform-wide singletons a concurrent CI
job, bootstrap, or admin write moves independently. The deterministic "the probe
performs no policy write" guard lives in the unit suite (``test_admin_llm.py``),
where the catalog service is a fake.

The non-credential cases (non-admin 403, malformed-body 422) live in
``test_llm_admin.py`` — they need no Bedrock and run on the ``component and not
llm`` CI leg that gates the merge.

Run with:
    make dev && make port-forward   # plus valid Bedrock credentials
    uv run pytest \
      packages/tests/integration/components/entmoot/test_llm_admin_write_path.py -v
"""

import asyncio
import os
import time

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.llm,
    # Gate on Entmoot so an unhealthy Entmoot fails clearly (require_entmoot)
    # instead of surfacing as a confusing 503/connection-refused mid-test.
    pytest.mark.usefixtures("require_entmoot"),
]

# A syntactically valid ModelRef (passes body validation, region matches the
# pattern) that names no real foundation model / inference profile, so the
# provider rejects the invocation. It is absent from the catalog, so a failed
# probe against it promotes nothing.
_NONINVOCABLE_MODEL_ID = "us.anthropic.claude-does-not-exist-v0"

# Bounded wait for the bootstrap-configured primary, mirroring
# configured_llm_policy in the sibling suite — long enough to ride out a
# configure-llm-policy phase finishing concurrently, well under the 120s timeout.
_PRIMARY_WAIT_SECONDS = 60.0
_PRIMARY_POLL_INTERVAL_SECONDS = 2.0


async def _selectable_model_ids(
    client: httpx.AsyncClient, entmoot_url: str, headers: dict[str, str]
) -> set[str]:
    """The set of currently-selectable model ids from the discovery snapshot."""
    response = await client.get(
        f"{entmoot_url}/admin/llm/models",
        params={"selectable": "true"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return {model["ref"]["model_id"] for model in response.json()}


@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
)
class TestLLMAdminModelTestWritePath:
    @pytest.mark.timeout(120)
    async def test_probe_of_configured_primary_succeeds(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        """The policy's primary — the ref executions bind — probes clean.

        Reads the primary from ``GET /admin/llm/settings`` rather than an
        arbitrary ``selectable[0]``: ``selectable`` is derived from declared
        metadata, so a snapshot entry may never have been invoked and can fail
        live for needing an inference profile or throttling, whereas the primary
        is the model ``_resolve_model_candidates`` actually routes to. An
        unconfigured policy is a FAIL naming the bootstrap, not a skip — the
        ``llm`` leg deploys with a policy, so a missing one is a real failure
        (the skip-vs-fail polarity in ``fixtures/services.py``)."""
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        # Poll for the configured primary rather than reading once: configure-
        # llm-policy runs as its own deploy phase, so an llm leg can start inside
        # the brief window where the policy row exists with no primary yet. Match
        # the sibling suite's tolerance (configured_llm_policy) — wait, then FAIL
        # (not skip) naming the bootstrap, since the llm leg deploys with a policy.
        primary = None
        deadline = time.monotonic() + _PRIMARY_WAIT_SECONDS
        while time.monotonic() < deadline:
            settings = await admin_client.get(
                f"{entmoot_url}/admin/llm/settings",
                headers=headers,
            )
            assert settings.status_code == 200, settings.text
            primary = settings.json().get("primary")
            if primary:
                break
            await asyncio.sleep(_PRIMARY_POLL_INTERVAL_SECONDS)
        if not primary:
            pytest.fail(
                f"Platform LLM policy has no primary model after "
                f"{_PRIMARY_WAIT_SECONDS:.0f}s. Environment bootstrap "
                "(configure-llm-policy.sh) stores and verifies one before this "
                "suite runs; its absence is a real failure, not a skippable "
                "precondition."
            )

        response = await admin_client.post(
            f"{entmoot_url}/admin/llm/models/test",
            json=primary,
            headers=headers,
        )

        assert response.status_code == 200, response.text
        result = response.json()
        # The verdict — not merely HTTP 200. Carry the probed ref and provider
        # error so a lost-access / policy-drift failure is legible in CI.
        assert result["success"] is True, (
            f"probe of primary {primary} returned success=False: "
            f"{result.get('error')!r}"
        )
        # The result describes the model that was probed.
        assert result["ref"]["provider"] == primary["provider"]
        assert result["ref"]["model_id"] == primary["model_id"]
        assert result["ref"]["region"] == primary["region"]
        # A well-formed ModelTestResult: a passing probe verified tool use.
        assert isinstance(result["latency_ms"], int)
        assert result["tool_use_unsupported"] is False

    @pytest.mark.timeout(120)
    async def test_probe_of_noninvocable_model_reports_graceful_failure(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_workspace_id: str,
    ) -> None:
        """A provider rejection is a 200 with success=false, not an error.

        The ref is well-formed (so it clears body validation and reaches the
        provider) but names no real model, so Bedrock rejects the invocation.
        The contract turns that into a graceful ``ModelTestResult`` rather than a
        500, and — because the model is not in the catalog — promotes nothing."""
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        bogus_ref = {
            "provider": "bedrock_runtime",
            "model_id": _NONINVOCABLE_MODEL_ID,
            "region": "us-east-1",
        }
        response = await admin_client.post(
            f"{entmoot_url}/admin/llm/models/test",
            json=bogus_ref,
            headers=headers,
        )

        assert response.status_code == 200, response.text
        result = response.json()
        # The verdict is failure — a rejection is not an HTTP error.
        assert result["success"] is False
        # A well-formed ModelTestResult echoing the probed ref. The error string
        # is provider-dependent, so assert its type, not its content.
        assert result["ref"]["model_id"] == _NONINVOCABLE_MODEL_ID
        assert isinstance(result["latency_ms"], int)
        assert isinstance(result["tool_use_unsupported"], bool)
        assert result["error"] is None or isinstance(result["error"], str)

        # A failed probe promotes nothing: the non-invocable ref is not
        # selectable afterward. (Ref-scoped, not exact set equality — the
        # selectable set is a platform singleton other jobs move.)
        assert _NONINVOCABLE_MODEL_ID not in await _selectable_model_ids(
            admin_client, entmoot_url, headers
        )

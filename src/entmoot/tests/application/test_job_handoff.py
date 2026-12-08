"""Tests for the token handoff between a job's submitter and its worker."""

import json

import pytest

from fangorn.entmoot.application.job_handoff import (
    REDACTED_TOKEN,
    job_fields,
    resolve_auth_token,
    stash_auth_token,
)
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.heartwood import RequestContext

CONTEXT = RequestContext(principal_id="u-1", workspace_id="ws-1", auth_token="live")


class _KV:
    def __init__(self) -> None:
        self.strings: dict[str, str] = {}

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.strings[key] = value

    async def get(self, key: str) -> str | None:
        return self.strings.get(key)


class TestJobHandoff:
    async def test_the_stream_carries_a_reference_the_worker_resolves(self) -> None:
        kv = _KV()
        token_ref, request_context = await stash_auth_token(kv, "exec-1", CONTEXT)
        payload = ScriptJobPayload(
            execution_id="exec-1", script_id="s-1", request_context=request_context
        )

        fields = job_fields(payload, token_ref)
        resolved = await resolve_auth_token(kv, payload.get_request_context(), fields)

        assert "live" not in json.dumps(fields)
        assert resolved.auth_token == "live"

    async def test_an_expired_token_is_refused_rather_than_run_redacted(
        self,
    ) -> None:
        redacted = CONTEXT.model_copy(update={"auth_token": REDACTED_TOKEN})

        with pytest.raises(ValueError, match="expired"):
            await resolve_auth_token(_KV(), redacted, {"auth_token_ref": "auth:x"})
